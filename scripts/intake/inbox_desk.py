#!/usr/bin/env python3
"""Inbox desk aggregation, approval-gated actions, resumable apply-all, and undo-all."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Callable
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


import sys as _sys
from pathlib import Path as _Path

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import hashlib
import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from intake import archive_batch, archive_eviction, archive_replica, asset_library_index, clone_copy, footage_tiers, photo_judgment, project_usage, split_long_video, take_assets
from scripts.atomic_write import write_json_atomic
from scripts.constants import LONG_VIDEO_SEGMENT_MAX_MS
from scripts.media import stable_json_hash
from scripts.media_ops.scan_media_manifest import staging_root
from scripts.runtime_paths import local_media_root
from studio.desk import jobs
from studio.desk.sessions import DeskError, _locked
from studio.inbox_manifest import load_scan

_LOGGER = logging.getLogger(__name__)
_SKIP_ANSWER_VALUES = frozenset({"", "先不写", "不写日期"})
_LEGACY_NUM_KEY_RE = re.compile(r"^\d+$")
_LEGACY_ALBUM_KEY_RE = re.compile(r"^b\d+$")
_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_USAGE_CACHE_LOCK = threading.Lock()
_USAGE_CACHE: dict[str, tuple[JsonValue, dict[str, list[str]]]] = {}
_PENDING_CACHE_LOCK = threading.Lock()
_PENDING_CACHE: dict[tuple[str, str], tuple[JsonValue, tuple[bool, bool]]] = {}
_SCAN_JSON_RE = re.compile(r"^[a-f0-9]{64}\.json$")
_STATE_JSON_RE = re.compile(r"^desk-state-[a-f0-9]{64}\.json$")

_CUT_REASON_LABELS = {
    "blur": "糊了",
    "black": "黑屏",
    "dark": "太暗",
    "accidental": "误触",
    "too_short": "不到 1 秒",
    "short": "不到 1 秒",
    "unreadable": "打不开",
    "corrupt": "打不开",
    "exact_dup": "完全相同",
    "near_dup": "几乎一样",
    "dup": "完全相同",
}

_CLEAN_GROUP_TITLES = {
    archive_eviction.CLEAN_KIND_EXACT_DUP: "和另一张完全相同",
    archive_eviction.CLEAN_KIND_TOO_SHORT: "不到 1 秒的片段",
    archive_eviction.CLEAN_KIND_PROXY: "有高清原件的小样",
}

_DEFAULT_DEST_OPTIONS = [
    "新建一件作品",
    "只入库，不放进作品",
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _circled_no(n: int) -> str:
    if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 20:
        return chr(0x2460 + n - 1)
    return f"({n})"


def _safe_bytes_text(size_bytes: int) -> str:
    if size_bytes >= 1_000_000_000:
        return f"{size_bytes / 1_000_000_000:.1f} GB"
    if size_bytes >= 1_000_000:
        return f"{size_bytes / 1_000_000:.0f} MB"
    if size_bytes >= 1_000:
        return f"{size_bytes / 1_000:.0f} KB"
    return f"{int(size_bytes)} B"


def _frame_url(scan_id: str, asset_id: str, sha256: str = "") -> str:
    digest = str(sha256 or "").strip().lower()
    if digest and len(digest) >= 8:
        return f"/api/footage/frame/{scan_id}/{asset_id}?v={digest[:8]}"
    return f"/api/footage/frame/{scan_id}/{asset_id}"


def _clip_url(scan_id: str, asset_id: str) -> str:
    return f"/api/footage/clip/{scan_id}/{asset_id}"


def _state_dir(app: StudioApplication) -> Path:
    store = getattr(app, "store", None)
    sd = getattr(store, "state_dir", None)
    if sd is not None:
        return Path(sd)
    return staging_root()


def _desk_state_path(plan_id: str) -> Path:
    if not isinstance(plan_id, str) or not _HEX64_RE.fullmatch(plan_id):
        raise DeskError(422, "invalid_plan_id", "计划编号无效。")
    root = staging_root()
    path = root / f"desk-state-{plan_id}.json"
    if path.resolve() != path:
        raise DeskError(403, "path_invalid", "暂存路径不可用。")
    return path


def _apply_all_path(plan_id: str) -> Path:
    if not isinstance(plan_id, str) or not _HEX64_RE.fullmatch(plan_id):
        raise DeskError(422, "invalid_plan_id", "计划编号无效。")
    root = staging_root()
    path = root / f"desk-all-{plan_id}.json"
    if path.resolve() != path:
        raise DeskError(403, "path_invalid", "暂存路径不可用。")
    return path


def _read_json_optional(path: Path) -> JsonRecord | None:
    try:
        if path.is_symlink():
            raise DeskError(503, "state_unreadable", "整理进度记录异常。")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise DeskError(503, "state_unreadable", "整理进度记录格式不对。")
        return data
    except FileNotFoundError:
        return None
    except DeskError:
        raise
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise DeskError(503, "state_unreadable", "整理进度记录读不到。") from exc


def _save_json(path: Path, data: JsonRecord) -> None:
    write_json_atomic(path, data, random_temp=True, fsync=True, cleanup="error", allow_nan=False)


def _index_path(app: StudioApplication) -> Path | None:
    explicit = getattr(app, "asset_index_path", None)
    if explicit is not None:
        return Path(explicit)
    store = getattr(app, "store", None)
    sd = getattr(store, "state_dir", None)
    if sd is None:
        return None
    return Path(sd) / "asset-library" / asset_library_index.INDEX_NAME


def _stat_sig(path: Path | None) -> tuple[str, int, int] | None:
    if path is None:
        return None
    try:
        st = path.lstat()
        return (str(path), int(st.st_mtime_ns), int(st.st_size))
    except FileNotFoundError:
        return (str(path), -1, -1)
    except OSError:
        return None


def _usage_fingerprint(app: StudioApplication) -> JsonValue:
    """Build an mtime-based fingerprint so read_desk skips rescanning unchanged docs."""
    idx_path = _index_path(app)
    idx_sig = _stat_sig(idx_path)
    if idx_sig is None:
        return None
    checker = getattr(app, "check_assets_in_use", None)
    checker_sig = id(checker) if callable(checker) else None
    store = getattr(app, "store", None)
    if store is None or not hasattr(store, "list_projects"):
        return (idx_sig, checker_sig, ())
    try:
        projects = store.list_projects()
    except (DeskError, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        _LOGGER.warning("inbox_desk usage fingerprint projects unreadable: %s", type(exc).__name__)
        return None
    if not isinstance(projects, list):
        return None
    has_ws = hasattr(store, "local_workspace_path")
    doc_sigs: list[tuple[JsonValue, ...]] = []
    for project in sorted(projects, key=lambda p: str(p.get("id") or "") if isinstance(p, dict) else ""):
        if not isinstance(project, dict):
            return None
        pid = project.get("id")
        if not pid or not has_ws:
            continue
        try:
            ws = store.local_workspace_path(pid)
        except Exception as exc:
            if getattr(exc, "code", None) in project_usage._UNCONNECTED_CODES or isinstance(exc, FileNotFoundError):
                doc_sigs.append((str(pid), "unconnected"))
                continue
            return None
        if not ws:
            doc_sigs.append((str(pid), "empty"))
            continue
        ws_path = Path(ws)
        if project_usage._is_external_volume_missing(ws_path):
            return None
        try:
            if not ws_path.is_dir():
                doc_sigs.append((str(pid), "missing_dir"))
                continue
        except OSError:
            return None
        pair = []
        for rel in project_usage._PROJECT_DOCS:
            sig = _stat_sig(ws_path / rel)
            if sig is None:
                return None
            pair.append(sig)
        doc_sigs.append((str(pid), tuple(pair)))
    return (idx_sig, checker_sig, tuple(doc_sigs))


def _cached_assets_in_use(app: StudioApplication) -> dict[str, list[str]]:
    """Return mtime-cached usage map for read_desk; never used on write operations."""
    cache_key = str(_state_dir(app))
    # Custom hook may return dynamic values without changing file mtimes.
    if callable(getattr(app, "check_assets_in_use", None)):
        return project_usage.assets_in_use(app)
    fingerprint = _usage_fingerprint(app)
    if fingerprint is not None:
        with _USAGE_CACHE_LOCK:
            cached = _USAGE_CACHE.get(cache_key)
            if cached is not None and cached[0] == fingerprint:
                return cached[1]
    usage_map = project_usage.assets_in_use(app)
    if fingerprint is not None:
        with _USAGE_CACHE_LOCK:
            _USAGE_CACHE[cache_key] = (fingerprint, usage_map)
    return usage_map


def _fresh_assets_in_use(app: StudioApplication) -> dict[str, list[str]]:
    """Always query project_usage fresh before archive, trash, skip, clean, or undo."""
    return project_usage.assets_in_use(app)


def _read_json_strict(path: Path, code: str, message: str) -> JsonRecord | None:
    try:
        if path.is_symlink():
            raise DeskError(503, code, message)
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise DeskError(503, code, message)
        return data
    except FileNotFoundError:
        return None
    except DeskError:
        raise
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise DeskError(503, code, message) from exc


def _handled_identities(app: StudioApplication) -> tuple[set[str], set[str]]:
    """Return (sha256_set, asset_id_set) for archived, split, trashed, and skipped items.

    BE-11: corrupt/unreadable index, split receipt, tier receipt, or skips store raises 503.
    """
    shas: set[str] = set()
    asset_ids: set[str] = set()

    # 1) Archived & split entries in asset library index
    idx_path = _index_path(app)
    if idx_path is not None and idx_path.exists():
        try:
            index = asset_library_index.load_index(idx_path)
        except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
            raise DeskError(503, "index_unreadable", "素材索引读不到，原来的文件没有动。") from exc
        for asset in index.get("assets") or []:
            if not isinstance(asset, dict):
                continue
            for key in ("asset_id", "originalAssetId"):
                val = asset.get(key)
                if isinstance(val, str) and val.strip():
                    asset_ids.add(val.strip())
            for candidate in (asset.get("sha256"), asset.get("source_sha256")):
                if isinstance(candidate, str) and candidate.strip():
                    shas.add(candidate.strip().lower())
            for version in asset.get("versions") or []:
                if not isinstance(version, dict):
                    continue
                v_orig = version.get("originalAssetId")
                if isinstance(v_orig, str) and v_orig.strip():
                    asset_ids.add(v_orig.strip())
                vsha = version.get("sha256")
                if isinstance(vsha, str) and vsha.strip():
                    shas.add(vsha.strip().lower())

    sd = _state_dir(app)

    # 2) Completed split_long_video receipts (recognizes split originals even across rescans)
    split_dir = sd / "receipts"
    if split_dir.is_dir():
        for path in split_dir.glob("*.json"):
            rec = _read_json_strict(path, "receipt_unreadable", "切分回执读不到，原来的文件没有动。")
            if not rec or rec.get("status") != "completed":
                continue
            orig_id = rec.get("originalAssetId")
            orig_sha = rec.get("originalSha256")
            if isinstance(orig_id, str) and orig_id.strip():
                asset_ids.add(orig_id.strip())
            if isinstance(orig_sha, str) and orig_sha.strip():
                shas.add(orig_sha.strip().lower())

    # 3) Applied trash receipts from footage_tiers
    tier_dir = sd / "tier-receipts"
    if tier_dir.is_dir():
        for path in tier_dir.glob("*.json"):
            rec = _read_json_strict(path, "receipt_unreadable", "删除回执读不到，原来的文件没有动。")
            if not rec or rec.get("status") != "applied":
                continue
            cut_mode = rec.get("cutMode", "trash")
            if cut_mode == "trash":
                res = rec.get("result") if isinstance(rec.get("result"), dict) else {}
                for aid in res.get("trashed") or []:
                    if isinstance(aid, str) and aid.strip():
                        asset_ids.add(aid.strip())
                for tr_wrap in rec.get("trashReceipts") or []:
                    if not isinstance(tr_wrap, dict):
                        continue
                    tr = tr_wrap.get("receipt") if isinstance(tr_wrap.get("receipt"), dict) else {}
                    for cand in tr.get("selected_candidates") or []:
                        if not isinstance(cand, dict):
                            continue
                        for key in ("asset_id", "assetId", "media_id"):
                            val = cand.get(key)
                            if isinstance(val, str) and val.strip():
                                asset_ids.add(val.strip())
                        for key in ("sha256", "content_sha256", "source_sha256", "original_sha256"):
                            val = cand.get(key)
                            if isinstance(val, str) and val.strip():
                                shas.add(val.strip().lower())
            elif cut_mode == "skip":
                for aid in rec.get("skippedAssetIds") or []:
                    if isinstance(aid, str) and aid.strip():
                        asset_ids.add(aid.strip())

    # 4) Persistent skip store from footage_tiers
    skips_path = sd / "tier-skips.json"
    if skips_path.exists():
        store = _read_json_strict(skips_path, "receipt_unreadable", "跳过记录读不到，原来的文件没有动。")
        skipped_map = (store or {}).get("skipped") if isinstance((store or {}).get("skipped"), dict) else {}
        for aid_key, entry in skipped_map.items():
            if isinstance(aid_key, str) and aid_key.strip():
                asset_ids.add(aid_key.strip())
            if isinstance(entry, dict):
                e_aid = entry.get("assetId")
                e_sha = entry.get("sha256")
                if isinstance(e_aid, str) and e_aid.strip():
                    asset_ids.add(e_aid.strip())
                if isinstance(e_sha, str) and e_sha.strip():
                    shas.add(e_sha.strip().lower())

    return shas, asset_ids


def _indexed_sha256_set(app: StudioApplication) -> set[str]:
    shas, _ = _handled_identities(app)
    return shas


def _load_plan_fresh(plan_id: str) -> JsonRecord | None:
    """Always read F02/F37 name plan fresh from disk; distinguish missing (None) from unreadable (503)."""
    from media_ops.rename_media_file import load_name_plan

    if not isinstance(plan_id, str) or not _HEX64_RE.fullmatch(plan_id):
        raise DeskError(422, "invalid_plan_id", "计划编号无效。")
    try:
        return load_name_plan(plan_id)
    except (ValueError, OSError, UnicodeDecodeError) as exc:
        raise DeskError(503, "plan_unreadable", "改名计划读不到，原来的文件没有动。") from exc


def _resolve_scan_and_plan(
    app: StudioApplication,
    *,
    scan_id: str | None = None,
    job_id: str | None = None,
    plan_id: str | None = None,
) -> tuple[str, JsonRecord, str, JsonRecord | None]:
    resolved_scan_id = scan_id
    if not resolved_scan_id and job_id:
        try:
            record = jobs._lookup(app, job_id)
        except jobs.JobError as exc:
            raise DeskError(exc.http_status, exc.code, "没找到那次扫描记录。") from exc
        if record.get("kind") != "footage":
            raise DeskError(404, "job_missing", "没找到那次扫描记录。")
        resolved_scan_id = str(record.get("inputRevision") or "")

    name_plan = _load_plan_fresh(plan_id) if plan_id else None
    if not resolved_scan_id and isinstance(name_plan, dict):
        sid = name_plan.get("scanId")
        if isinstance(sid, str) and _HEX64_RE.fullmatch(sid):
            resolved_scan_id = sid

    if not resolved_scan_id or not _HEX64_RE.fullmatch(resolved_scan_id):
        raise DeskError(422, "invalid_scan_id", "请先提供有效的扫描编号。")

    scan_loader = getattr(app, "scan_loader", None)
    try:
        scan = scan_loader(resolved_scan_id) if callable(scan_loader) else load_scan(resolved_scan_id)
    except (ValueError, OSError) as exc:
        raise DeskError(503, "scan_unreadable", "扫描清单读不到，原来的文件没有动。") from exc
    if not isinstance(scan, dict) or not isinstance(scan.get("items"), list):
        from studio.inbox_manifest import load_partial_scan
        partial = load_partial_scan(app, resolved_scan_id) if scan is None and not callable(scan_loader) else None
        if partial is not None:
            scan = partial
        else:
            raise DeskError(404, "scan_missing", "没找到这批素材的扫描记录，请重新扫描。")

    if not plan_id:
        rows = [
            row for row in scan["items"]
            if isinstance(row, dict) and row.get("media_type") != "metadata"
        ]
        computed_id = stable_json_hash([
            resolved_scan_id,
            None,
            sorted((str(r.get("assetId") or r.get("media_id") or ""), str(r.get("sha256") or "")) for r in rows),
        ])
        candidate_plan = _load_plan_fresh(computed_id)
        if candidate_plan is not None:
            plan_id = computed_id
            name_plan = candidate_plan
        else:
            # Find any existing names-*.json referencing this scan_id.
            found = _find_latest_name_plan_for_scan(resolved_scan_id)
            if found is not None:
                plan_id, name_plan = found
            else:
                state_pid = _find_latest_desk_state_for_scan(resolved_scan_id)
                plan_id = state_pid or computed_id
                name_plan = None
    elif name_plan is None:
        # Custom app.plan_loader support (mirrors archive_batch._read_plan_and_scan).
        plan_loader = getattr(app, "plan_loader", None)
        if callable(plan_loader):
            loaded = plan_loader(plan_id)
            if isinstance(loaded, dict):
                name_plan = loaded

    return resolved_scan_id, scan, plan_id, name_plan


def _find_latest_name_plan_for_scan(scan_id: str) -> tuple[str, JsonRecord] | None:
    root = staging_root()
    if not root.is_dir():
        return None
    best: tuple[int, float, str, JsonRecord] | None = None
    for path in root.glob("names-*.json"):
        pid = path.stem[len("names-"):]
        if not _HEX64_RE.fullmatch(pid):
            continue
        plan = _load_plan_fresh(pid)
        if not isinstance(plan, dict) or plan.get("scanId") != scan_id:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
        rev = int(plan.get("revision") or 0)
        key = (rev, mtime, pid, plan)
        if best is None or (rev, mtime) > (best[0], best[1]):
            best = key
    if best is None:
        return None
    return best[2], best[3]


def _find_latest_desk_state_for_scan(scan_id: str) -> str | None:
    root = staging_root()
    if not root.is_dir():
        return None
    best: tuple[int, float, str] | None = None
    for path in root.glob("desk-state-*.json"):
        pid = path.stem[len("desk-state-"):]
        if not _HEX64_RE.fullmatch(pid):
            continue
        state = _read_json_optional(path)
        if not isinstance(state, dict) or state.get("scanId") != scan_id:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
        rev = int(state.get("revision") or 0)
        if best is None or (rev, mtime) > (best[0], best[1]):
            best = (rev, mtime, pid)
    return best[2] if best is not None else None


def _safe_nonneg_int(raw: JsonValue) -> tuple[int, bool]:
    if raw is None:
        return 0, True
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return 0, False
    return raw, True


def _build_reading(
    app: StudioApplication,
    scan_id: str,
    scan: JsonRecord,
    read_count: int,
) -> JsonRecord | None:
    """Build top-level footage.desk.reading from live scan manifest + desk-jobs ledger."""
    from studio.inbox_manifest import find_footage_job

    log = logging.getLogger(__name__)
    disc_raw = scan.get("disconnected") if "disconnected" in scan else None
    ph_raw = scan.get("placeholders") if "placeholders" in scan else None
    disconnected, disc_ok = _safe_nonneg_int(disc_raw)
    placeholders, ph_ok = _safe_nonneg_int(ph_raw)
    meta_corrupt = not (disc_ok and ph_ok)
    if meta_corrupt:
        log.warning(
            "扫描清单状态字段异常 %s: disconnected=%r placeholders=%r",
            scan_id, disc_raw, ph_raw,
        )
    incomplete = bool(scan.get("incomplete")) or meta_corrupt
    record, eff_state, unreadable_newer = find_footage_job(app, scan_id)

    state: str | None = None
    waiting = 0
    if disconnected > 0:
        state = "disconnected"
    elif incomplete or eff_state in ("stopped", "interrupted"):
        state = "stopped"
    elif placeholders > 0:
        state = "placeholders"
        waiting = placeholders
    if state is None:
        return None

    job_id: str | None = None
    can_resume = False
    if record is not None and not unreadable_newer and not meta_corrupt:
        owner = record.get("owner")
        folder = owner.get("folder") if isinstance(owner, dict) else None
        has_folder = isinstance(folder, str) and bool(folder.strip())
        if state == "placeholders":
            ok_state = eff_state == "done" or (
                eff_state in ("stopped", "interrupted")
                and record.get("resumable") is True
                and record.get("charged") is not None
            )
        else:
            ok_state = (
                eff_state in ("stopped", "interrupted")
                and record.get("resumable") is True
                and record.get("charged") is not None
            )
        if has_folder and ok_state:
            rid = record.get("jobId")
            if isinstance(rid, str) and rid:
                job_id = rid
                can_resume = True

    return {
        "state": state,
        "jobId": job_id,
        "canResume": can_resume,
        "read": read_count,
        "waiting": waiting,
    }


def _default_desk_state(plan_id: str, scan_id: str) -> JsonRecord:
    return {
        "schemaVersion": 2,
        "planId": plan_id,
        "scanId": scan_id,
        "revision": 0,
        "answers": {},
        "questionRegistry": {},
        "nextQuestionNo": 1,
        "albumRegistry": {},
        "answerUndo": {},
        "albumUndo": {},
        "askComplete": False,
        "keptIds": [],
        "albumOverrides": {},
        "lanes": {"ask": "todo", "put": "todo", "cut": "todo"},
        "toldGroups": [],
        "archiveReceipts": [],
        "splitReceipts": [],
        "commits": [],
        "trashReceiptId": None,
        "commitHistory": [],
        "trashHistory": [],
        "updatedAt": _now_iso(),
    }


def _migrate_legacy_desk_state(state: JsonRecord, plan_id: str) -> bool:
    """Drop unmappable legacy positional keys (1/2, b1/b2) and log instead of mis-assigning."""
    changed = False
    raw_answers = state.get("answers")
    if isinstance(raw_answers, dict):
        dropped_q: list[str] = []
        clean_answers: JsonRecord = {}
        for k, v in raw_answers.items():
            ks = str(k)
            if _LEGACY_NUM_KEY_RE.fullmatch(ks):
                dropped_q.append(ks)
            else:
                clean_answers[ks] = v
        if dropped_q:
            _LOGGER.warning(
                "Dropped legacy numeric desk answer keys for plan %s: %s",
                plan_id[:12],
                sorted(dropped_q),
            )
            state["answers"] = clean_answers
            changed = True

    reg = state.get("albumRegistry") if isinstance(state.get("albumRegistry"), dict) else {}
    raw_overrides = state.get("albumOverrides")
    if isinstance(raw_overrides, dict):
        dropped_a: list[str] = []
        clean_ov: JsonRecord = {}
        for k, v in raw_overrides.items():
            ks = str(k)
            if _LEGACY_ALBUM_KEY_RE.fullmatch(ks) and ks not in reg:
                dropped_a.append(ks)
            else:
                clean_ov[ks] = v
        if dropped_a:
            _LOGGER.warning(
                "Dropped legacy positional album override keys for plan %s: %s",
                plan_id[:12],
                sorted(dropped_a),
            )
            state["albumOverrides"] = clean_ov
            changed = True
    return changed


def _load_desk_state(plan_id: str, scan_id: str) -> tuple[Path, JsonRecord]:
    path = _desk_state_path(plan_id)
    saved = _read_json_optional(path)
    if saved is None:
        return path, _default_desk_state(plan_id, scan_id)
    state = _default_desk_state(plan_id, scan_id)
    state.update(saved)
    state["planId"] = plan_id
    state["scanId"] = scan_id
    _migrate_legacy_desk_state(state, plan_id)
    return path, state


def _check_revision(state: JsonRecord, expected_revision: int | None, *, required: bool = False) -> None:
    if expected_revision is None:
        if required:
            raise DeskError(422, "revision_required", "缺少版本号，请重新读取后再试。")
        return
    current = int(state.get("revision") or 0)
    if type(expected_revision) is not int or expected_revision != current:
        raise DeskError(
            409,
            "stale_revision",
            "内容有变化，已更新到最新",
        )


def _stale_error(current_revision: int) -> tuple[int, JsonRecord]:
    return 409, {
        "ok": False,
        "error": {
            "code": "stale_revision",
            "message": "内容有变化，已更新到最新",
            "currentRevision": current_revision,
        },
    }


def _item_asset_id(row: JsonRecord) -> str:
    return str(row.get("assetId") or row.get("media_id") or "")


def _item_sha(row: JsonRecord) -> str:
    return str(row.get("sha256") or "").strip().lower()


def _item_bytes(row: JsonRecord) -> int:
    for key in ("bytes", "size_bytes", "sizeBytes", "size"):
        val = row.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
            return int(val)
    mb = row.get("size_mb")
    if isinstance(mb, (int, float)) and not isinstance(mb, bool) and mb >= 0:
        return int(round(float(mb) * 1024 * 1024))
    return 0


def _format_iso_date(ymd: str) -> str:
    digits = re.sub(r"[^0-9]", "", str(ymd or "").strip())
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return ""


def _item_auto_date(row: JsonRecord) -> str:
    for key in ("capturedDate", "captured_date", "date"):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            digits = re.sub(r"[^0-9]", "", val.strip()[:10])
            if len(digits) == 8:
                return digits
    ts = row.get("capturedAt") or row.get("captured_at") or row.get("captured_local") or row.get("timestamp")
    if isinstance(ts, str):
        text = ts.strip()
        if re.fullmatch(r"\d{8}", text):
            return text
        if len(text) >= 10:
            digits = re.sub(r"[^0-9]", "", text[:10])
            if len(digits) == 8:
                return digits
    return ""


def _item_date(row: JsonRecord, name_entry: JsonRecord | None = None) -> str:
    if isinstance(name_entry, dict):
        nd = name_entry.get("date")
        if isinstance(nd, str) and nd.strip():
            digits = re.sub(r"[^0-9]", "", nd.strip())
            if len(digits) >= 8:
                return digits[:8]
    return _item_auto_date(row)


def _parse_cn_num(token: str) -> int | None:
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    text = token.strip()
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    if "十" in text:
        left, _, right = text.partition("十")
        if (left and left not in digits) or (right and right not in digits):
            return None
        return (digits[left] if left else 1) * 10 + (digits[right] if right else 0)
    return digits.get(text)


def _normalize_answer_date(raw: JsonValue, rows: list[JsonRecord], name_lookup: dict[str, JsonRecord] | None = None) -> str | None:
    """Normalize human/spoken date answer to YYYYMMDD using scan's dominant year/month when omitted."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or text in _SKIP_ANSWER_VALUES:
        return None
    m_full = re.search(r"(\d{4})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})", text)
    if m_full:
        y, mo, d = int(m_full.group(1)), int(m_full.group(2)), int(m_full.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}{mo:02d}{d:02d}"
    m_compact = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", text)
    if m_compact:
        return text
    # Infer fallback year/month from existing items in scan.
    ym_counts: dict[tuple[int, int], int] = {}
    for r in rows:
        entry = (name_lookup or {}).get(_item_asset_id(r))
        ymd = _item_date(r, entry)
        if len(ymd) == 8:
            key = (int(ymd[:4]), int(ymd[4:6]))
            ym_counts[key] = ym_counts.get(key, 0) + 1
    if ym_counts:
        fb_year, fb_month = max(ym_counts.items(), key=lambda kv: kv[1])[0]
    else:
        now = datetime.now()
        fb_year, fb_month = now.year, now.month
    m_md = re.search(r"(?:(\d{1,2}|[一二三四五六七八九十]{1,2})\s*月\s*)?(\d{1,2}|[一二三四五六七八九十]{1,3})\s*[日号]", text)
    if m_md:
        mo = _parse_cn_num(m_md.group(1)) if m_md.group(1) else fb_month
        d = _parse_cn_num(m_md.group(2))
        if mo and d and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{fb_year:04d}{mo:02d}{d:02d}"
    return None


def _date_label(ymd: str) -> str:
    clean = re.sub(r"[^0-9]", "", ymd or "")
    if len(clean) == 8:
        return f"{int(clean[4:6])} 月 {int(clean[6:8])} 日"
    return "没写日期"


def _item_place(row: JsonRecord, name_entry: JsonRecord | None = None) -> str:
    if isinstance(name_entry, dict) and isinstance(name_entry.get("place"), str):
        return name_entry["place"].strip()
    for key in ("place", "location", "place_or_event", "placeOrEvent"):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _item_ext(row: JsonRecord) -> str:
    for key in ("ext", "extension", "filename", "relative_path", "absolute_path"):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            suffix = Path(val).suffix.lower().lstrip(".")
            if suffix:
                return suffix
            if key in ("ext", "extension"):
                return val.strip().lower().lstrip(".")
    return "mov" if str(row.get("media_type") or row.get("mediaType") or "").lower() == "video" else "jpg"


def _is_video_row(row: JsonRecord) -> bool:
    mt = str(row.get("media_type") or row.get("mediaType") or "").lower()
    if mt == "video":
        return True
    if mt in ("image", "photo"):
        return False
    return _item_ext(row) in {"mov", "mp4", "m4v", "mkv", "avi", "webm"}


def _is_unreadable_row(row: JsonRecord) -> bool:
    if row.get("unreadable") is True:
        return True
    if str(row.get("status") or "").lower() in {"unreadable", "error", "failed", "corrupt"}:
        return True
    if str(row.get("image_health") or row.get("imageHealth") or "").lower() in {"unreadable", "corrupt", "broken"}:
        return True
    if row.get("error"):
        return True
    return False


def _asset_is_in_use(asset_id: str, sha: str, usage_map: dict[str, list[str]]) -> bool:
    if asset_id and asset_id in usage_map:
        return True
    if sha and sha in usage_map:
        return True
    return False


def _resolve_source_label(scan: JsonRecord, rows: list[JsonRecord], cut_mode: str) -> str:
    explicit = scan.get("sourceLabel") or scan.get("source_label")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    if cut_mode == "skip":
        for row in rows:
            abs_path = str(row.get("absolute_path") or row.get("path") or "")
            if abs_path.startswith("/Volumes/"):
                parts = Path(abs_path).parts
                if len(parts) >= 3:
                    return f"外接盘 {parts[2]}"
        return "相机卡"
    return "照片筛选"


def _resolve_cut_mode_for_scan(scan: JsonRecord, rows: list[JsonRecord]) -> str:
    explicit_kind = str(scan.get("sourceKind") or scan.get("source_kind") or "").lower()
    if explicit_kind in {"camera_card", "card", "sd_card", "external", "removable"}:
        return "skip"
    paths: list[Path] = []
    scan_root = scan.get("source_root") or scan.get("sourceRoot") or scan.get("folder")
    if isinstance(scan_root, str) and scan_root.strip():
        paths.append(Path(scan_root))
    for row in rows:
        raw_p = row.get("absolute_path") or row.get("source_path") or row.get("sourcePath") or row.get("path")
        if isinstance(raw_p, str) and raw_p.strip():
            paths.append(Path(raw_p))
    try:
        return footage_tiers.resolve_cut_mode(
            paths,
            media_root=local_media_root(),
            items=rows,
        )
    except footage_tiers.FootageTiersError:
        return "skip"


def _find_look_job(app: StudioApplication, plan_id: str) -> tuple[JsonRecord | None, bool]:
    """Return (job_record, is_live) for the most relevant look job matching plan_id."""
    folder = _state_dir(app) / "desk-jobs"
    if not folder.is_dir():
        return None, False
    candidates: list[tuple[int, float, JsonRecord, bool]] = []
    for path in sorted(folder.glob("*.json")):
        try:
            record = jobs._read(path)
        except (jobs.JobError, OSError):
            continue
        if not isinstance(record, dict):
            continue
        progress = record.get("progress")
        if not isinstance(progress, dict) or progress.get("planId") != plan_id:
            continue
        state = str(record.get("state") or "")
        live = False
        if state in {"running", "stopping"}:
            live = bool(jobs._live(record.get("owner")))
        priority = {
            "running": 4 if live else 3,
            "stopping": 4 if live else 3,
            "failed": 2,
            "interrupted": 2,
            "queued": 1,
            "stopped": 1,
            "done": 0,
        }.get(state, 0)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
        candidates.append((priority, mtime, record, live))
    if not candidates:
        return None, False
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    _, _, record, live = candidates[0]
    return record, live


def _build_naming_and_recovery(
    app: StudioApplication,
    plan_id: str,
    name_plan: JsonRecord | None,
    new_rows: list[JsonRecord],
) -> tuple[JsonRecord, JsonRecord | None, set[str] | None]:
    """Return (naming, reviewRecovery, reviewed_asset_ids_or_None).

    When naming.state == "running", reviewed_asset_ids limits lane counts to assets
    already written into the live name plan while counts.total stays the full count.
    """
    total_frames = len(new_rows)
    analysis = (name_plan.get("analysis") or {}) if isinstance(name_plan, dict) else {}
    manual = (name_plan.get("manual") or {}) if isinstance(name_plan, dict) else {}
    reviewed_ids: set[str] = {
        str(k) for k, v in analysis.items() if v
    } | {
        str(k) for k, v in manual.items() if isinstance(v, dict) and v.get("picture")
    }
    cap_val = name_plan.get("cap") if isinstance(name_plan, dict) else None
    ask_extra = name_plan.get("askExtraCost") if isinstance(name_plan, dict) else None
    if not (isinstance(ask_extra, (int, float)) and not isinstance(ask_extra, bool) and ask_extra > 0):
        ask_extra = None

    job_record, is_live = _find_look_job(app, plan_id)
    if job_record is not None:
        progress = job_record.get("progress") if isinstance(job_record.get("progress"), dict) else {}
        state = str(job_record.get("state") or "")
        done_frames = int(progress.get("completedFrames", len(reviewed_ids)) or 0)
        job_total_frames = int(progress.get("totalFrames", total_frames) or total_frames)
        job_cap = progress.get("cap", cap_val)

        if state in {"running", "stopping"} and is_live:
            naming = {
                "state": "running",
                "doneFrames": done_frames,
                "totalFrames": job_total_frames,
                "cap": job_cap,
                "jobId": job_record.get("jobId"),
                "askExtraCost": ask_extra,
            }
            return naming, None, reviewed_ids

        dead_running = state in {"running", "stopping"} and not is_live
        charge_unknown = (
            dead_running
            or state == "interrupted"
            or (state == "failed" and job_record.get("charged") is None)
        )
        if charge_unknown:
            recovery = progress.get("reviewRecovery") if isinstance(progress.get("reviewRecovery"), dict) else None
            if recovery is None:
                recovery = {
                    "state": "charge_unknown",
                    "askId": progress.get("askId"),
                    "completedCalls": int(progress.get("completedCalls") or 0),
                    "totalCalls": int(progress.get("totalCalls") or 0),
                    "completedFrames": done_frames,
                    "totalFrames": job_total_frames,
                }
            else:
                recovery = dict(recovery)
                recovery.setdefault("state", "charge_unknown")
            naming = {
                "state": "charge_unknown",
                "doneFrames": int(recovery.get("completedFrames", done_frames) or 0),
                "totalFrames": int(recovery.get("totalFrames", job_total_frames) or job_total_frames),
                "cap": job_cap,
                "jobId": job_record.get("jobId"),
                "askExtraCost": ask_extra,
            }
            return naming, recovery, reviewed_ids if reviewed_ids else set()

    if isinstance(name_plan, dict):
        if (
            name_plan.get("reviewDone") is True
            or name_plan.get("changedBy") in {"model", "manual"}
            or (len(reviewed_ids) > 0 and not name_plan.get("needsReview"))
        ):
            done = (
                total_frames
                if (name_plan.get("reviewDone") is True or not name_plan.get("needsReview"))
                else (len(reviewed_ids) if reviewed_ids else total_frames)
            )
            naming = {
                "state": "done",
                "doneFrames": done,
                "totalFrames": total_frames,
                "cap": cap_val,
                "askExtraCost": ask_extra,
            }
            return naming, None, None

    naming = {
        "state": "none",
        "doneFrames": len(reviewed_ids),
        "totalFrames": total_frames,
        "cap": cap_val,
        "askExtraCost": ask_extra,
    }
    return naming, None, None


def _build_name_lookup(name_plan: JsonRecord | None) -> dict[str, JsonRecord]:
    lookup: dict[str, JsonRecord] = {}
    if not isinstance(name_plan, dict):
        return lookup
    for entry in name_plan.get("names") or []:
        if not isinstance(entry, dict):
            continue
        aid = str(entry.get("assetId") or "")
        if aid:
            lookup[aid] = entry
    return lookup


def _resolve_locked_tier(
    row: JsonRecord,
    entry: JsonRecord,
    judgment: JsonRecord | None,
    kept_set: set[str],
) -> JsonRecord | None:
    aid = _item_asset_id(row)
    if aid and aid in kept_set:
        reason = str(entry.get("tierReason") or "") if entry.get("tierBy") == "human" and entry.get("tier") == "可能有用" else ""
        return {
            "tier": footage_tiers.TIER_MAYBE,
            "tierReason": reason,
            "tierBy": photo_judgment.TIER_BY_HUMAN,
            "sourceKind": str((judgment or {}).get("sourceKind") or entry.get("judgeSourceKind") or ""),
            "flaw": str((judgment or {}).get("flaw") or entry.get("flaw") or ""),
            "reasonCode": "",
        }
    if entry.get("tierBy") == photo_judgment.TIER_BY_HUMAN and entry.get("tier") in footage_tiers.VALID_TIERS:
        return {
            "tier": str(entry["tier"]),
            "tierReason": str(entry.get("tierReason") or ""),
            "tierBy": photo_judgment.TIER_BY_HUMAN,
            "sourceKind": str(entry.get("judgeSourceKind") or (judgment or {}).get("sourceKind") or ""),
            "flaw": str(entry.get("flaw") or (judgment or {}).get("flaw") or ""),
            "reasonCode": str((judgment or {}).get("reasonCode") or ""),
        }
    if isinstance(judgment, dict) and judgment.get("tier") in footage_tiers.VALID_TIERS:
        return {
            "tier": str(judgment["tier"]),
            "tierReason": str(judgment.get("tierReason") or ""),
            "tierBy": photo_judgment.normalize_tier_by(judgment.get("decidedBy"), fallback=photo_judgment.TIER_BY_JUDGE),
            "sourceKind": str(judgment.get("sourceKind") or ""),
            "flaw": str(judgment.get("flaw") or ""),
            "reasonCode": str(judgment.get("reasonCode") or ""),
        }
    if entry.get("tierBy") in photo_judgment.LOCKED_TIER_SOURCES and entry.get("tier") in footage_tiers.VALID_TIERS:
        return {
            "tier": str(entry["tier"]),
            "tierReason": str(entry.get("tierReason") or ""),
            "tierBy": str(entry["tierBy"]),
            "sourceKind": str(entry.get("judgeSourceKind") or ""),
            "flaw": str(entry.get("flaw") or ""),
            "reasonCode": "",
        }
    return None


def _row_defect_warning(row: JsonRecord) -> str:
    if _is_unreadable_row(row):
        return str(row.get("detail") or row.get("error") or "这个文件打不开")
    explicit_reason = str(row.get("reasonCode") or row.get("defectCode") or "").strip().lower()
    if explicit_reason in _CUT_REASON_LABELS:
        return str(row.get("detail") or row.get("reasonDetail") or _CUT_REASON_LABELS[explicit_reason])
    return ""


def _classify_cuts(
    rows: list[JsonRecord],
    usage_map: dict[str, list[str]],
    name_lookup: dict[str, JsonRecord] | None = None,
    extra_keepers: dict[str, JsonRecord] | None = None,
    judgments_by_sha: dict[str, JsonRecord] | None = None,
    kept_ids: set[str] | None = None,
    defect_warnings: dict[str, str] | None = None,
) -> dict[str, JsonRecord]:
    """Classify cut suggestions combining judgments, metadata, live duplicate verification, and modelOpinion."""
    cuts: dict[str, JsonRecord] = {}
    sanitized: list[JsonRecord] = []
    row_by_id: dict[str, JsonRecord] = {}
    active_ids: set[str] = set()
    model_opinions: dict[str, JsonRecord] = {}
    locked_tiers: dict[str, JsonRecord] = {}
    kept_set = {str(x) for x in (kept_ids or ())}
    judgments_map = judgments_by_sha if isinstance(judgments_by_sha, dict) else {}
    sha_counts: dict[str, int] = {}
    for row in rows:
        sha = _item_sha(row)
        if sha:
            sha_counts[sha] = sha_counts.get(sha, 0) + 1
    keepers_map = extra_keepers if isinstance(extra_keepers, dict) else {}
    for k_sha in keepers_map:
        if k_sha in sha_counts:
            sha_counts[k_sha] += 1

    # Add already-archived keepers purely as Boundary-3 reference items (never suggested for cut).
    seen_sanitized_ids: set[str] = set()
    for k_sha, k_row in keepers_map.items():
        if k_sha not in sha_counts or sha_counts[k_sha] < 2:
            continue
        k_aid = _item_asset_id(k_row)
        if not k_aid or k_aid in seen_sanitized_ids:
            continue
        k_meta: JsonRecord = {
            "assetId": k_aid,
            "mediaType": "video" if _is_video_row(k_row) else "image",
            "bytes": _item_bytes(k_row),
            "sha256": k_sha,
            "capturedDate": _item_date(k_row),
            "place": _item_place(k_row),
            "inUse": True,
            "isRepresentative": True,
        }
        k_abs = k_row.get("absolute_path") or k_row.get("path")
        if isinstance(k_abs, str) and k_abs:
            k_meta["path"] = k_abs
        sanitized.append(k_meta)
        seen_sanitized_ids.add(k_aid)

    for row in rows:
        aid = _item_asset_id(row)
        if not aid:
            continue
        active_ids.add(aid)
        row_by_id[aid] = row
        sha = _item_sha(row)
        in_use = _asset_is_in_use(aid, sha, usage_map)
        if in_use:
            # Boundary 4: assets used by any work can NEVER be suggested for cut.
            continue
        entry = (name_lookup or {}).get(aid) or {}
        judgment = judgments_map.get(sha.lower()) if sha else None
        locked = _resolve_locked_tier(row, entry, judgment, kept_set)
        if locked is not None:
            warn = _row_defect_warning(row)
            if warn and defect_warnings is not None:
                defect_warnings[aid] = warn
            # Folder-sourced 建议删 is shown in desk UI but never enters cutItems automatically.
            if locked["tier"] == footage_tiers.TIER_CUT and locked["sourceKind"] == photo_judgment.SOURCE_KIND_FOLDER:
                continue
            locked_tiers[aid] = locked
            meta: JsonRecord = {
                "assetId": aid,
                "mediaType": "video" if _is_video_row(row) else "image",
                "bytes": _item_bytes(row),
                "sha256": sha,
                "capturedDate": _item_date(row, entry),
                "place": _item_place(row, entry),
                "event": str(entry.get("event") or ""),
                "inUse": False,
            }
            if sha and sha_counts.get(sha, 0) >= 2:
                abs_p = row.get("absolute_path") or row.get("path")
                if isinstance(abs_p, str) and abs_p:
                    meta["path"] = abs_p
            for k in ("duration_sec", "durationSec", "sharpness", "brightness", "luma", "image_health", "imageHealth",
                      "blurry", "is_black", "black", "accidental", "capturedAt", "captured_at"):
                if k in row:
                    meta[k] = row[k]
            if aid not in seen_sanitized_ids:
                sanitized.append(meta)
                seen_sanitized_ids.add(aid)
            continue
        if _is_unreadable_row(row):
            cuts[aid] = {
                "reasonCode": "unreadable",
                "reasonLabel": "打不开",
                "detail": str(row.get("detail") or row.get("error") or "这个文件打不开，可以先移走"),
                "look": "broken",
                "bytes": _item_bytes(row),
            }
            continue
        explicit_tier = str(row.get("suggestedTier") or row.get("tier") or "").strip()
        explicit_reason = str(row.get("reasonCode") or row.get("defectCode") or "").strip().lower()
        if explicit_tier == "建议删" or explicit_reason in _CUT_REASON_LABELS:
            code = explicit_reason or "blur"
            cuts[aid] = {
                "reasonCode": code,
                "reasonLabel": _CUT_REASON_LABELS.get(code, "建议删"),
                "detail": str(row.get("detail") or row.get("reasonDetail") or _CUT_REASON_LABELS.get(code, "建议删")),
                "look": str(row.get("look") or "soft"),
                "bytes": _item_bytes(row),
            }
            continue
        if entry.get("tier") in footage_tiers.VALID_TIERS:
            model_opinions[aid] = {
                "tier": entry["tier"],
                "reason": str(entry.get("tierReason") or entry.get("reason") or ""),
                "confidence": str(entry.get("confidence") or "medium"),
                "uncertain": bool(entry.get("uncertain")),
            }
        meta: JsonRecord = {
            "assetId": aid,
            "mediaType": "video" if _is_video_row(row) else "image",
            "bytes": _item_bytes(row),
            "sha256": sha,
            "capturedDate": _item_date(row, entry),
            "place": _item_place(row, entry),
            "event": str(entry.get("event") or ""),
            "inUse": False,
        }
        # Only attach path for duplicate-SHA candidates so Boundary 3 can verify the live keeper.
        if sha and sha_counts.get(sha, 0) >= 2:
            abs_p = row.get("absolute_path") or row.get("path")
            if isinstance(abs_p, str) and abs_p:
                meta["path"] = abs_p
        for k in ("duration_sec", "durationSec", "sharpness", "brightness", "luma", "image_health", "imageHealth",
                  "blurry", "is_black", "black", "accidental", "capturedAt", "captured_at"):
            if k in row:
                meta[k] = row[k]
        if aid not in seen_sanitized_ids:
            sanitized.append(meta)
            seen_sanitized_ids.add(aid)

    if sanitized:
        tier_results = footage_tiers.suggest_tiers(
            sanitized,
            model_opinions=model_opinions or None,
            locked_tiers=locked_tiers or None,
            in_use_checker=lambda aid: (aid not in active_ids) or _asset_is_in_use(aid, _item_sha(row_by_id.get(aid) or {}), usage_map),
        )
        for entry in tier_results:
            aid = str(entry.get("assetId") or "")
            if entry.get("defectWarning") and defect_warnings is not None and aid not in defect_warnings:
                defect_warnings[aid] = str(entry["defectWarning"])
            if entry.get("canDelete") is False:
                continue
            if aid in active_ids and entry.get("tier") == footage_tiers.TIER_CUT and aid not in cuts:
                code = str(entry.get("reasonCode") or "blur")
                cut_rec: JsonRecord = {
                    "reasonCode": code,
                    "reasonLabel": str(entry.get("reasonLabel") or _CUT_REASON_LABELS.get(code, "建议删")),
                    "detail": str(entry.get("detail") or _CUT_REASON_LABELS.get(code, "建议删")),
                    "look": str(entry.get("look") or "soft"),
                    "bytes": int(entry.get("bytes") or _item_bytes(row_by_id.get(aid) or {})),
                }
                if entry.get("keepAssetId"):
                    cut_rec["keepAssetId"] = str(entry["keepAssetId"])
                if entry.get("keepSha256"):
                    cut_rec["keepSha256"] = str(entry["keepSha256"])
                cuts[aid] = cut_rec
    return cuts


def _album_id_for_origin(ymd: str, place: str) -> str:
    return f"alb-{stable_json_hash([ymd, place])[:10]}"


def _build_questions(
    scan_id: str,
    rows: list[JsonRecord],
    cut_ids: set[str],
    kept_ids: set[str],
    name_plan: JsonRecord | None,
    name_lookup: dict[str, JsonRecord],
    answers: JsonRecord,
    question_registry: JsonRecord | None = None,
    next_question_no: int = 1,
) -> tuple[list[JsonRecord], dict[str, list[str]]]:
    """Build questions with stable IDs and monotonic display numbers (answered questions stay)."""
    uncertain_set = {str(x) for x in ((name_plan or {}).get("uncertain") or [])}
    reg = question_registry if isinstance(question_registry, dict) else {}
    eligible_by_id: dict[str, JsonRecord] = {}
    eligible: list[JsonRecord] = []
    for row in rows:
        aid = _item_asset_id(row)
        if not aid or aid in cut_ids or aid in kept_ids:
            continue
        eligible.append(row)
        eligible_by_id[aid] = row

    used_nos = {
        int(entry["no"])
        for entry in reg.values()
        if isinstance(entry, dict) and isinstance(entry.get("no"), int) and entry["no"] >= 1
    }
    cursor_no = max([int(next_question_no or 1), *(n + 1 for n in used_nos)])
    assigned_nos: dict[str, int] = {}

    def _alloc_no(qid: str) -> int:
        if qid in assigned_nos:
            return assigned_nos[qid]
        prev = reg.get(qid)
        if isinstance(prev, dict) and isinstance(prev.get("no"), int) and prev["no"] >= 1:
            no = int(prev["no"])
        else:
            nonlocal cursor_no
            no = cursor_no
            cursor_no += 1
        assigned_nos[qid] = no
        return no

    def _ans_fields(qid: str) -> tuple[JsonValue, str | None]:
        ans = answers.get(qid)
        if ans is None:
            return None, None
        if isinstance(ans, dict):
            return ans.get("value"), str(ans.get("by") or "human")
        return ans, "human"

    questions_by_id: dict[str, JsonRecord] = {}
    asset_qids: dict[str, list[str]] = {}

    # Seed previously registered questions whose assets are still present (answered stay editable).
    for qid, meta_rec in reg.items():
        if not isinstance(meta_rec, dict):
            continue
        q_aids = [str(a) for a in (meta_rec.get("assetIds") or []) if str(a) in eligible_by_id]
        if not q_aids:
            continue
        # Only resurrect registered questions that have been answered or still exist in active scan.
        if qid not in answers:
            continue
        no = _alloc_no(qid)
        val, by = _ans_fields(qid)
        kind = str(meta_rec.get("kind") or "name")
        q_meta = dict(meta_rec.get("meta") or {})
        short_base = str(meta_rec.get("shortLabel") or "")
        if not short_base:
            if kind == "name":
                short_base = "是什么"
            elif kind == "day":
                short_base = f"{_date_label(str(q_meta.get('date') or ''))}在哪"
            else:
                short_base = "哪天拍的"
        questions_by_id[qid] = {
            "id": qid,
            "no": no,
            "kind": kind,
            "assetIds": q_aids,
            "frames": [_frame_url(scan_id, a, _item_sha(eligible_by_id[a])) for a in q_aids[:3]],
            "ask": str(meta_rec.get("ask") or short_base),
            "why": str(meta_rec.get("why") or ""),
            "shortName": f"{_circled_no(no)} {short_base}",
            "options": list(meta_rec.get("options") or ["先不写"]),
            "defaultOption": str(meta_rec.get("defaultOption") or "先不写"),
            "answer": val,
            "answeredBy": by,
            "fileCount": len(q_aids),
            "meta": q_meta,
        }
        for a in q_aids:
            asset_qids.setdefault(a, []).append(qid)

    missing_place_by_day: dict[str, list[JsonRecord]] = {}
    missing_date_rows: list[JsonRecord] = []

    # 1) Individual uncertain-name questions
    for row in eligible:
        aid = _item_asset_id(row)
        qid = f"q:name:{aid}"
        if aid in uncertain_set or qid in questions_by_id:
            if qid in questions_by_id:
                continue
            no = _alloc_no(qid)
            entry = name_lookup.get(aid) or {}
            options = list(entry.get("options") or [])
            if not options:
                guess = str(entry.get("picture") or row.get("what") or "先按画面记")
                options = [guess, "先不写"]
            val, by = _ans_fields(qid)
            questions_by_id[qid] = {
                "id": qid,
                "no": no,
                "kind": "name",
                "assetIds": [aid],
                "frames": [_frame_url(scan_id, aid, _item_sha(row))],
                "ask": str(entry.get("question") or f"「{entry.get('picture') or aid}」是什么？"),
                "why": str(entry.get("reason") or "画面看不太清"),
                "shortName": f"{_circled_no(no)} 是什么",
                "options": options,
                "defaultOption": options[0],
                "answer": val,
                "answeredBy": by,
                "fileCount": 1,
                "meta": {
                    "date": _item_date(row, entry),
                    "place": _item_place(row, entry),
                    "event": str(entry.get("event") or ""),
                    "scene": str(entry.get("scene") or ""),
                    "ext": _item_ext(row),
                    "tags": list(entry.get("tags") or []),
                },
            }
            asset_qids.setdefault(aid, []).append(qid)

    # 2) Missing place grouped by date, missing date grouped together
    for row in eligible:
        aid = _item_asset_id(row)
        if aid in asset_qids:
            continue
        entry = name_lookup.get(aid) or {}
        ymd = _item_date(row, entry)
        place = _item_place(row, entry)
        if not ymd:
            missing_date_rows.append(row)
        elif not place:
            missing_place_by_day.setdefault(ymd, []).append(row)

    for ymd in sorted(missing_place_by_day):
        group_rows = missing_place_by_day[ymd]
        qid = f"q:day:{ymd}"
        if qid in questions_by_id:
            continue
        no = _alloc_no(qid)
        aids = [_item_asset_id(r) for r in group_rows]
        label = _date_label(ymd)
        val, by = _ans_fields(qid)
        options = ["先不写"]
        questions_by_id[qid] = {
            "id": qid,
            "no": no,
            "kind": "day",
            "assetIds": aids,
            "frames": [_frame_url(scan_id, _item_asset_id(r), _item_sha(r)) for r in group_rows[:3]],
            "ask": f"{label}在哪拍的？",
            "why": f"共 {len(group_rows)} 个素材没写地点",
            "shortName": f"{_circled_no(no)} {label}在哪",
            "options": options,
            "defaultOption": "先不写",
            "answer": val,
            "answeredBy": by,
            "fileCount": len(group_rows),
            "meta": {"date": ymd, "ext": _item_ext(group_rows[0])},
        }
        for aid in aids:
            asset_qids.setdefault(aid, []).append(qid)

    if missing_date_rows:
        qid = "q:date:missing"
        if qid not in questions_by_id:
            no = _alloc_no(qid)
            aids = [_item_asset_id(r) for r in missing_date_rows]
            val, by = _ans_fields(qid)
            options = ["不写日期"]
            questions_by_id[qid] = {
                "id": qid,
                "no": no,
                "kind": "date",
                "assetIds": aids,
                "frames": [_frame_url(scan_id, _item_asset_id(r), _item_sha(r)) for r in missing_date_rows[:3]],
                "ask": f"这 {len(missing_date_rows)} 个素材哪天拍的？",
                "why": "没读到拍摄日期",
                "shortName": f"{_circled_no(no)} 哪天拍的",
                "options": options,
                "defaultOption": "不写日期",
                "answer": val,
                "answeredBy": by,
                "fileCount": len(missing_date_rows),
                "meta": {"ext": _item_ext(missing_date_rows[0])},
            }
            for aid in aids:
                asset_qids.setdefault(aid, []).append(qid)

    questions = sorted(questions_by_id.values(), key=lambda q: q["no"])
    return questions, asset_qids


def _pending_new_work_id(title: str) -> str:
    return f"new:{stable_json_hash(title)[:10]}"


def _is_pending_new_work(to_work: JsonValue) -> bool:
    if not isinstance(to_work, dict):
        return False
    rid = str(to_work.get("id") or "").strip()
    return bool(to_work.get("isNew")) or rid.startswith("new:")


def _work_options_with_error(app: StudioApplication) -> tuple[list[dict[str, str]], str | None]:
    """Return (options, error_message); options sorted most-recently-modified first."""
    store = getattr(app, "store", None)
    raw_projects: list[JsonRecord] = []
    if store is not None and hasattr(store, "list_projects"):
        try:
            for proj in store.list_projects() or []:
                if isinstance(proj, dict):
                    raw_projects.append(proj)
        except Exception as exc:
            _LOGGER.warning("Failed to list projects for desk work options: %s", type(exc).__name__)
            return [], "作品列表读不到，暂时没法选放进哪件作品。"
    raw_projects.sort(
        key=lambda p: str(p.get("updated_at") or p.get("updatedAt") or p.get("created_at") or p.get("createdAt") or ""),
        reverse=True,
    )
    opts: list[dict[str, str]] = []
    seen: set[str] = set()
    for proj in raw_projects:
        pid = str(proj.get("id") or proj.get("project_id") or "").strip()
        title = str(proj.get("title") or proj.get("name") or "").strip()
        if pid and title and pid not in seen:
            seen.add(pid)
            opts.append({"id": pid, "title": title})
    return opts, None


def _work_options(app: StudioApplication) -> list[dict[str, str]]:
    """Return [{id, title}] sorted most-recently-modified first (UI appends 新建/只入库)."""
    opts, _ = _work_options_with_error(app)
    return opts


def _index_project_hints_with_error(app: StudioApplication) -> tuple[dict[tuple[str, str], str], str | None]:
    """Map (ymd, place) -> project_id from existing asset library index entries."""
    hints: dict[tuple[str, str], str] = {}
    idx_path = _index_path(app)
    if idx_path is None or not idx_path.exists():
        return hints, None
    try:
        index = asset_library_index.load_index(idx_path)
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
        _LOGGER.warning("Failed to load asset index for desk project hints: %s", type(exc).__name__)
        return hints, "素材索引读不到，暂时没法自动猜放进哪件作品。"
    for asset in index.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        raw_date = str(asset.get("capturedAt") or "")
        ymd = re.sub(r"[^0-9]", "", raw_date[:10])[:8]
        place = str(asset.get("place") or "").strip()
        if not ymd or not place:
            continue
        pid = str(asset.get("source_project") or "").strip()
        if not pid:
            uses = asset.get("uses") or []
            if isinstance(uses, list) and uses:
                first_use = uses[0]
                if isinstance(first_use, dict):
                    pid = str(first_use.get("projectId") or first_use.get("project_id") or first_use.get("id") or "").strip()
                elif isinstance(first_use, str):
                    pid = first_use.strip()
        if pid:
            hints.setdefault((ymd, place), pid)
    return hints, None


def _index_project_hints(app: StudioApplication) -> dict[tuple[str, str], str]:
    hints, _ = _index_project_hints_with_error(app)
    return hints


def _guess_to_work(
    ymd: str,
    effective_place: str,
    work_options: list[dict[str, str]],
    index_hints: dict[tuple[str, str], str],
    ov: JsonRecord,
) -> JsonRecord | None:
    """Guess destination work per §7: override -> same day+place in index -> unique title match -> null."""
    opts_by_id = {o["id"]: o for o in work_options}
    if "toWork" in ov:
        raw = ov["toWork"]
        if raw is None:
            return None
        if isinstance(raw, dict):
            rid = str(raw.get("id") or "").strip()
            rtitle = str(raw.get("title") or "").strip()
            if rid in opts_by_id:
                return dict(opts_by_id[rid])
            if rid and rtitle:
                out: JsonRecord = {"id": rid, "title": rtitle}
                if raw.get("isNew") or rid.startswith("new:"):
                    out["isNew"] = True
                return out
            return None
        if isinstance(raw, str):
            text = raw.strip()
            if not text or "只入库" in text or "不放进" in text:
                return None
            for o in work_options:
                if o["id"] == text or o["title"] == text:
                    return dict(o)
            return None
    if ymd != "unknown" and effective_place and effective_place != "未写地点":
        hinted_id = index_hints.get((ymd, effective_place))
        if hinted_id and hinted_id in opts_by_id:
            return dict(opts_by_id[hinted_id])
        matches = [o for o in work_options if effective_place in o["title"]]
        if len(matches) == 1:
            return dict(matches[0])
    return None


def _build_albums(
    scan_id: str,
    put_rows: list[JsonRecord],
    name_lookup: dict[str, JsonRecord],
    overrides: JsonRecord,
    work_options: list[dict[str, str]],
    usage_map: dict[str, list[str]],
    album_registry: JsonRecord | None = None,
    index_hints: dict[tuple[str, str], str] | None = None,
    judgments_by_sha: dict[str, JsonRecord] | None = None,
    kept_ids: set[str] | None = None,
    defect_warnings: dict[str, str] | None = None,
) -> list[JsonRecord]:
    from media_ops.rename_media_file import _part

    judgments_map = judgments_by_sha if isinstance(judgments_by_sha, dict) else {}
    kept_set = {str(x) for x in (kept_ids or ())}
    warnings_map = defect_warnings if isinstance(defect_warnings, dict) else {}
    reg = album_registry if isinstance(album_registry, dict) else {}
    asset_to_reg_album: dict[str, str] = {}
    for reg_id, meta_rec in reg.items():
        if not isinstance(meta_rec, dict):
            continue
        for aid in meta_rec.get("memberIds") or []:
            asset_to_reg_album[str(aid)] = str(reg_id)

    grouped: dict[str, JsonRecord] = {}
    for row in put_rows:
        aid = _item_asset_id(row)
        entry = name_lookup.get(aid) or {}
        ymd = _item_date(row, entry) or "unknown"
        place = _item_place(row, entry) or "未写地点"
        reg_alb_id = asset_to_reg_album.get(aid)
        if reg_alb_id:
            alb_id = reg_alb_id
        else:
            alb_id = _album_id_for_origin(ymd, place)
        bucket = grouped.setdefault(alb_id, {"ymd": ymd, "place": place, "items": []})
        if bucket["ymd"] == "unknown" and ymd != "unknown":
            bucket["ymd"] = ymd
        if bucket["place"] == "未写地点" and place != "未写地点":
            bucket["place"] = place
        bucket["items"].append(row)

    ordered = sorted(
        grouped.items(),
        key=lambda kv: (kv[1]["ymd"], kv[1]["place"], kv[0]),
        reverse=True,
    )

    albums: list[JsonRecord] = []
    for album_id, bucket in ordered:
        ymd = bucket["ymd"]
        place = bucket["place"]
        items = bucket["items"]
        ov = overrides.get(album_id) if isinstance(overrides.get(album_id), dict) else {}
        item_edits = ov.get("itemEdits") if isinstance(ov.get("itemEdits"), dict) else {}
        effective_place = str(ov.get("place", place)).strip()
        if effective_place == "未写地点":
            effective_place = ""
        videos = sum(1 for r in items if _is_video_row(r))
        photos = len(items) - videos
        best_count = 0
        for r in items:
            r_aid = _item_asset_id(r)
            r_entry = name_lookup.get(r_aid) or {}
            r_sha = _item_sha(r)
            r_locked = _resolve_locked_tier(r, r_entry, judgments_map.get(r_sha.lower()) if r_sha else None, kept_set)
            r_tier = (r_locked or {}).get("tier") or r_entry.get("tier")
            if r.get("best") or r_entry.get("best") or r_tier == footage_tiers.TIER_BEST:
                best_count += 1
        first = items[0]
        first_id = _item_asset_id(first)
        first_entry = name_lookup.get(first_id) or {}
        first_sha = _item_sha(first)

        # Group scenes
        scene_groups: dict[str, list[JsonRecord]] = {}
        long_videos: list[JsonRecord] = []
        long_modes = ov.get("longModes") if isinstance(ov.get("longModes"), dict) else {}
        for r in items:
            aid = _item_asset_id(r)
            entry = name_lookup.get(aid) or {}
            ed = item_edits.get(aid) if isinstance(item_edits.get(aid), dict) else {}
            scene_name = str(ed.get("scene") or entry.get("scene") or effective_place or "未分组")
            scene_groups.setdefault(scene_name, []).append(r)

            dur_ms_raw = r.get("duration_ms") or r.get("durationMs")
            dur_sec = r.get("duration_sec") or r.get("durationSec") or 0
            if isinstance(dur_ms_raw, (int, float)) and not isinstance(dur_ms_raw, bool) and dur_ms_raw > 0:
                dur_ms = int(dur_ms_raw)
                dur_s = dur_ms / 1000.0
            elif isinstance(dur_sec, (int, float)) and not isinstance(dur_sec, bool) and dur_sec > 0:
                dur_s = float(dur_sec)
                dur_ms = int(round(dur_s * 1000))
            else:
                dur_ms = 0
                dur_s = 0.0
            if _is_video_row(r) and dur_ms > LONG_VIDEO_SEGMENT_MAX_MS:
                in_use = _asset_is_in_use(aid, _item_sha(r), usage_map)
                mins, secs = divmod(int(dur_s), 60)
                plan_segs = entry.get("segments") if isinstance(entry.get("segments"), list) else []
                if in_use:
                    lv_state = "blocked"
                    lv_mode = "whole"
                    blocked_reason = "有作品正在使用"
                elif not plan_segs:
                    lv_state = "no_cuts"
                    lv_mode = "whole"
                    blocked_reason = "AI 还没看过这条，先整段入库"
                else:
                    lv_state = "default"
                    lv_mode = str(long_modes.get(aid) or ov.get("longMode") or "cut")
                    if lv_mode not in ("cut", "whole"):
                        lv_mode = "cut"
                    blocked_reason = None
                long_videos.append({
                    "assetId": aid,
                    "title": str(ed.get("title") or entry.get("picture") or r.get("what") or Path(str(r.get("filename") or aid)).stem),
                    "durationText": f"{mins}:{secs:02d}",
                    "parts": len(plan_segs),
                    "mode": lv_mode,
                    "state": lv_state,
                    "blockedReason": blocked_reason,
                    "ranges": [dict(seg) for seg in plan_segs if isinstance(seg, dict)],
                })

        scenes: list[JsonRecord] = []
        for s_idx, (s_name, s_rows) in enumerate(scene_groups.items(), start=1):
            s_items = []
            for r in s_rows:
                aid = _item_asset_id(r)
                entry = name_lookup.get(aid) or {}
                ed = item_edits.get(aid) if isinstance(item_edits.get(aid), dict) else {}
                sha = _item_sha(r)
                judgment = judgments_map.get(sha.lower()) if sha else None
                locked = _resolve_locked_tier(r, entry, judgment, kept_set)
                eff_tier = (locked or {}).get("tier") or entry.get("tier")
                eff_reason = (locked or {}).get("tierReason") if locked is not None else entry.get("tierReason")
                eff_by = (locked or {}).get("tierBy") or entry.get("tierBy")
                what = str(ed.get("what") or entry.get("picture") or (judgment or {}).get("picture") or r.get("what") or aid)
                s_item: JsonRecord = {
                    "assetId": aid,
                    "title": str(ed.get("title") or what),
                    "fileName": str(entry.get("name") or entry.get("fileName") or r.get("filename") or f"{aid}.{_item_ext(r)}"),
                    "best": bool(ed.get("best", r.get("best") or entry.get("best") or eff_tier == footage_tiers.TIER_BEST)),
                    "ext": _item_ext(r),
                    "place": _item_place(r, entry),
                    "event": str(entry.get("event") or ""),
                    "what": what,
                    "date": _format_iso_date(_item_date(r, entry)),
                    "autoDate": _format_iso_date(_item_auto_date(r)),
                    "time": str(entry.get("time") or (ed.get("time") if isinstance(ed.get("time"), str) else "")),
                    "seq": entry.get("manualSeq"),
                    "autoSeq": str(entry.get("autoSeq") or entry.get("seq") or "01"),
                    "scene": s_name,
                    "tags": list(ed.get("tags") or entry.get("tags") or []),
                    "frame": _frame_url(scan_id, aid, sha),
                    "clipUrl": _clip_url(scan_id, aid),
                }
                if entry.get("seqNotice"):
                    s_item["seqNotice"] = str(entry["seqNotice"])
                if eff_tier in footage_tiers.VALID_TIERS:
                    s_item["tier"] = eff_tier
                    s_item["tierReason"] = str(eff_reason or "")
                    if eff_by:
                        s_item["tierBy"] = str(eff_by)
                if locked is not None and locked.get("flaw"):
                    s_item["flaw"] = locked["flaw"]
                if locked is not None and locked.get("sourceKind"):
                    s_item["judgeSourceKind"] = locked["sourceKind"]
                    if eff_tier == footage_tiers.TIER_CUT and locked["sourceKind"] == photo_judgment.SOURCE_KIND_FOLDER:
                        s_item["deleteRequiresConfirm"] = True
                if aid in warnings_map:
                    s_item["defectWarning"] = warnings_map[aid]
                s_items.append(s_item)
            scenes.append({
                "key": f"{album_id}_s{s_idx}",
                "name": s_name,
                "count": len(s_rows),
                "restCount": max(0, len(s_rows) - 4),
                "items": s_items,
            })

        raw_dir = str(first_entry.get("directory") or "").strip("/")
        dir_parts = [p for p in raw_dir.split("/") if p]
        if len(dir_parts) >= 2 and re.fullmatch(r"\d{4}", dir_parts[0]):
            archive_dir = f"{dir_parts[0]} / {dir_parts[1]}"
        else:
            year = ymd[:4] if len(ymd) >= 4 and ymd[:4].isdigit() else "未写日期"
            archive_dir = f"{year} / {ymd}_{effective_place}" if ymd != "unknown" else f"{year} / {effective_place}"
        to_work = _guess_to_work(ymd, effective_place, work_options, index_hints or {}, ov)
        to_options: list[JsonRecord] = [dict(o) for o in work_options]
        if _is_pending_new_work(to_work) and not any(o["id"] == to_work["id"] for o in to_options):
            to_options.insert(0, dict(to_work))
        events = [str((name_lookup.get(_item_asset_id(r)) or {}).get("event") or "").strip() for r in items]
        times = [str((name_lookup.get(_item_asset_id(r)) or {}).get("time") or "").strip() for r in items]
        sample = str(first_entry.get("name") or first_entry.get("fileName") or first.get("filename") or f"{first_id}.{_item_ext(first)}")
        number = re.search(r"_(G\d+-\d+|\d+)$", Path(sample).stem)
        mixed = len(set(events)) > 1
        missing_places = sum(not _item_place(r, name_lookup.get(_item_asset_id(r))) for r in items)
        eff_ymd = str(ov.get("date") or _item_date(first, first_entry) or (ymd if ymd != "unknown" else ""))
        auto_ymd = _item_auto_date(first)
        album_time = str(ov.get("time") or (times[0] if times and len(set(times)) == 1 else ""))
        album_seq_start = ov.get("seqStart") if isinstance(ov.get("seqStart"), int) and not isinstance(ov.get("seqStart"), bool) else None
        seq_notices = [
            {"assetId": _item_asset_id(r), "message": str((name_lookup.get(_item_asset_id(r)) or {})["seqNotice"])}
            for r in items
            if (name_lookup.get(_item_asset_id(r)) or {}).get("seqNotice")
        ]
        albums.append({
            "id": album_id,
            "date": eff_ymd if eff_ymd != "unknown" else "",
            "autoDate": auto_ymd,
            "dayLabel": _date_label(eff_ymd or ymd),
            "place": effective_place,
            "event": "" if mixed else events[0],
            "time": album_time,
            "seqStart": album_seq_start,
            "autoSeqStart": str(first_entry.get("autoSeq") or (number[1] if number else "01")),
            "seqNotices": seq_notices,
            "eventMixed": mixed,
            "missingEvent": "" in events,
            "missingEventCount": events.count(""),
            "missingPlace": bool(missing_places),
            "missingPlaceCount": missing_places,
            "checked": bool(ov.get("checked", True)),
            "toWork": to_work,
            "toOptions": to_options,
            "count": len(items),
            "videoCount": videos,
            "photoCount": photos,
            "bestCount": best_count,
            "memo": str(ov.get("memo") or ""),
            "sampleName": sample,
            "sampleParts": {
                "date": str(first_entry.get("date") or eff_ymd or ymd).replace("-", ""),
                "place": _part(effective_place),
                "event": events[0],
                "picture": _part(str(first_entry.get("picture") or "")),
                "number": number[1] if number else "01",
                "extension": Path(sample).suffix,
            },
            "archiveDir": archive_dir,
            "coverFrame": _frame_url(scan_id, first_id, first_sha),
            "longVideos": long_videos,
            "scenes": scenes,
            "memberIds": [_item_asset_id(r) for r in items],
        })
    return albums


def _safe_clean_size_text(size_bytes: int) -> str:
    if size_bytes >= 1_000_000_000:
        val = size_bytes / 1_000_000_000
        return f"{val:.2f} GB" if abs(val - round(val, 1)) >= 0.005 else f"{val:.1f} GB"
    return _safe_bytes_text(size_bytes)


def _clean_group_note(
    kind: str,
    entries: list[JsonRecord],
    g_bytes: int,
    index: JsonRecord | None,
) -> str:
    all_images = all(
        str(e.get("relativePath") or "").lower().endswith((".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp"))
        for e in entries
    )
    all_videos = all(
        str(e.get("relativePath") or "").lower().endswith((".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".lrf"))
        for e in entries
    )
    unit = "张" if all_images else ("段" if all_videos else "项")
    parts = [f"{len(entries)} {unit}", _safe_clean_size_text(g_bytes)]
    if kind == archive_eviction.CLEAN_KIND_EXACT_DUP:
        if any(e.get("keepAssetId") for e in entries):
            parts.append("会留下最早的一张" if all_images else "会留下最早的一份")
    elif kind == archive_eviction.CLEAN_KIND_TOO_SHORT:
        durs = [
            float(e["durationSec"])
            for e in entries
            if isinstance(e.get("durationSec"), (int, float)) and not isinstance(e.get("durationSec"), bool)
        ]
        if len(entries) == 1 and durs:
            parts.append(f"{durs[0]:.1f} 秒")
            parts.append("像是误按")
        elif durs:
            parts.append(f"最短 {min(durs):.1f} 秒")
            parts.append("像是误按")
    elif kind == archive_eviction.CLEAN_KIND_PROXY and len(entries) == 1:
        master_id = str(entries[0].get("masterAssetId") or "")
        master_label = ""
        if master_id and isinstance(index, dict):
            master = asset_library_index.get_asset(index, master_id)
            if isinstance(master, dict):
                master_label = str(master.get("place") or "").strip()
                if not master_label:
                    rel = str(master.get("source_relative_path") or "")
                    parent_name = Path(rel).parent.name if rel else ""
                    if parent_name and parent_name != archive_batch.ARCHIVE_ROOT_DIRNAME:
                        master_label = re.sub(r"^\d{8}_", "", parent_name).strip()
        if master_label:
            parts.append(f"原件在「{master_label}」里")
    return "，".join(parts)


def _build_clean_box(app: StudioApplication, usage_map: dict[str, list[str]], scan_id: str = "") -> JsonRecord:
    idx_path = _index_path(app)
    if idx_path is None or not idx_path.exists():
        return {"totalCount": 0, "totalBytes": 0, "cleanableCount": 0, "cleanableBytes": 0, "groups": []}
    try:
        raw = archive_eviction.list_cleanable(app, in_use_assets=usage_map)
    except (archive_eviction.ArchiveEvictionError, asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
        return {
            "totalCount": 0,
            "totalBytes": 0,
            "cleanableCount": 0,
            "cleanableBytes": 0,
            "groups": [],
            "error": str(exc) or "库里多余的素材读不到，原来的文件没有动。",
        }
    index_for_notes: JsonRecord | None = None
    try:
        index_for_notes = asset_library_index.load_index(idx_path)
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError):
        index_for_notes = None
    groups: list[JsonRecord] = []
    total_count = 0
    total_bytes = 0
    cleanable_count = 0
    cleanable_bytes = 0
    for kind in archive_eviction.CLEAN_KINDS:
        entries = raw.get(kind) or []
        if not entries:
            continue

        def _entry_size(e: JsonRecord) -> int:
            raw_size = e.get("size")
            if raw_size is None:
                raw_size = e.get("bytes") if e.get("bytes") is not None else e.get("sizeBytes")
            return int(raw_size or 0)

        g_bytes = sum(_entry_size(e) for e in entries)
        g_cleanable = sum(1 for e in entries if e.get("canClean"))
        g_cleanable_bytes = sum(_entry_size(e) for e in entries if e.get("canClean"))
        total_count += len(entries)
        total_bytes += g_bytes
        cleanable_count += g_cleanable
        cleanable_bytes += g_cleanable_bytes
        items = [
            {
                "assetId": str(e.get("assetId") or ""),
                "title": str(e.get("title") or e.get("relativePath") or e.get("assetId") or ""),
                "bytes": _entry_size(e),
                "canClean": bool(e.get("canClean")),
                "blockedReason": e.get("blockedReason"),
                "keepAssetId": e.get("keepAssetId") or e.get("masterAssetId"),
                "checked": bool(e.get("canClean")),
                "frame": _frame_url(scan_id, str(e.get("assetId") or ""), str(e.get("sha256") or "")),
            }
            for e in entries
        ]
        groups.append({
            "key": kind,
            "title": _CLEAN_GROUP_TITLES.get(kind, kind),
            "note": _clean_group_note(kind, entries, g_bytes, index_for_notes),
            "count": len(entries),
            "bytes": g_bytes,
            "cleanableCount": g_cleanable,
            "items": items,
        })
    return {
        "totalCount": total_count,
        "totalBytes": total_bytes,
        "cleanableCount": cleanable_count,
        "cleanableBytes": cleanable_bytes,
        "groups": groups,
    }


def _build_gone_items_with_error(app: StudioApplication, scan_id: str) -> tuple[list[JsonRecord], str | None]:
    items_raw: list[JsonRecord] = []
    errors: list[str] = []
    try:
        recent = archive_eviction.list_recent_trashed(app)
        items_raw.extend(recent.get("items") or [])
    except (archive_eviction.ArchiveEvictionError, OSError, ValueError, TypeError) as exc:
        errors.append(str(exc) or "最近移走的记录读不到。")
    try:
        tier_recent = footage_tiers.list_recent_tier_trashed(app)
        items_raw.extend(tier_recent.get("items") or [])
    except (footage_tiers.FootageTiersError, OSError, ValueError, TypeError) as exc:
        errors.append(str(exc) or "最近删除回执读不到。")
    if errors and not items_raw:
        return [], "；".join(errors)
    items_raw.sort(key=lambda item: (str(item.get("trashedAt") or ""), str(item.get("receiptId") or "")), reverse=True)
    out: list[JsonRecord] = []
    for entry in items_raw:
        aid = str(entry.get("assetId") or "")
        sha = str(entry.get("sha256") or "")
        out.append({
            "receiptId": str(entry.get("receiptId") or ""),
            "assetId": aid,
            "title": str(entry.get("title") or entry.get("relativePath") or aid),
            "note": str(entry.get("note") or entry.get("trashedAt") or "最近移走的"),
            "restorable": bool(entry.get("restorable", True)),
            "frame": _frame_url(scan_id, aid, sha),
        })
    return out, ("；".join(errors) if errors else None)


def _build_gone_items(app: StudioApplication, scan_id: str) -> list[JsonRecord]:
    items, _ = _build_gone_items_with_error(app, scan_id)
    return items


def _build_topic_hint(app: StudioApplication, albums: list[JsonRecord]) -> JsonRecord | None:
    provider = getattr(app, "topic_hint_provider", None)
    if callable(provider):
        try:
            hint = provider(albums)
            return hint if isinstance(hint, dict) else None
        except (DeskError, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            _LOGGER.warning("inbox_desk topic hint unreadable: %s", type(exc).__name__)
            return {"state": "unreadable", "reason": "topic_hint_unreadable"}
    return None


def _build_done_summary(
    app: StudioApplication,
    scan_id: str,
    state: JsonRecord,
    lanes: JsonRecord,
    new_rows: list[JsonRecord],
    cut_mode: str,
    ask_count: int,
    put_count: int,
    cut_count: int,
    apply_all_journal: JsonRecord | None,
    name_lookup: dict[str, JsonRecord],
    scan_rows_by_id: dict[str, JsonRecord],
) -> JsonRecord | None:
    """Build doneSummary strictly from persisted archive/split/take/tier receipts on disk."""
    commits = state.get("commits") if isinstance(state.get("commits"), list) else []
    archive_refs: list[JsonRecord] = []
    split_refs: list[JsonRecord] = []
    take_refs: list[JsonRecord] = []
    not_taken_refs: list[JsonRecord] = []
    for c in commits:
        if not isinstance(c, dict):
            continue
        for ar in c.get("archiveReceipts") or []:
            if isinstance(ar, dict) and ar.get("receiptId"):
                archive_refs.append(ar)
        for sr in c.get("splitReceipts") or []:
            if isinstance(sr, dict) and sr.get("receiptId"):
                split_refs.append(sr)
        for tr in c.get("takeReceipts") or []:
            if isinstance(tr, dict) and tr.get("receiptId"):
                take_refs.append(tr)
        for nt in c.get("notTaken") or []:
            if isinstance(nt, dict) and nt.get("albumId"):
                not_taken_refs.append({
                    **nt,
                    "commitId": str(nt.get("commitId") or c.get("commitId") or ""),
                })
    trash_receipt_id = state.get("trashReceiptId")
    if not archive_refs and not trash_receipt_id:
        return None

    ask_done = ask_count == 0 or lanes.get("ask") == "done"
    put_done = lanes.get("put") == "done" or put_count == 0
    cut_done = lanes.get("cut") == "done" or cut_count == 0
    if not (ask_done and put_done and cut_done):
        return None

    # Load immutable archive receipts from disk (BE-11: corrupt raises 503).
    archived_count = 0
    frames_candidates: list[tuple[bool, str, str]] = []  # (is_best, asset_id, frame_url)
    works_map: dict[str, JsonRecord] = {}
    lib_only_count = 0
    lib_only_frames: list[str] = []
    not_taken_summary: list[JsonRecord] = []
    latest_ts = ""

    splits_by_album: dict[str, JsonRecord] = {}
    part_to_orig_id: dict[str, str] = {}
    for sr in split_refs:
        s_path = split_long_video._receipt_path(str(sr["receiptId"]), app=app)
        s_rcpt = _read_json_strict(s_path, "receipt_unreadable", "切分回执读不到，无法汇总完成情况。")
        if s_rcpt and s_rcpt.get("status") == "completed":
            alb_id = str(sr.get("albumId") or "")
            orig_aid = str(s_rcpt.get("originalAssetId") or sr.get("assetId") or "")
            parts_list = s_rcpt.get("parts") or []
            for p in parts_list:
                if isinstance(p, dict) and p.get("assetId") and orig_aid:
                    part_to_orig_id[str(p["assetId"])] = orig_aid
            if alb_id and alb_id not in splits_by_album:
                splits_by_album[alb_id] = {
                    "title": str(sr.get("title") or orig_aid or ""),
                    "parts": len(parts_list),
                }

    taken_by_album: dict[str, list[JsonRecord]] = {}
    seen_take_rcpt_ids: set[str] = set()
    for tr in take_refs:
        alb_id = str(tr.get("albumId") or "")
        rcpt_id = str(tr["receiptId"])
        try:
            t_rcpt = take_assets._load_receipt(app, rcpt_id)
        except take_assets.TakeAssetsError as exc:
            raise DeskError(exc.status, "receipt_unreadable", exc.message) from exc
        if isinstance(t_rcpt.get("created_at"), str) and t_rcpt["created_at"] > latest_ts:
            latest_ts = t_rcpt["created_at"]
        if alb_id and rcpt_id not in seen_take_rcpt_ids:
            seen_take_rcpt_ids.add(rcpt_id)
            taken_by_album.setdefault(alb_id, []).append(t_rcpt)

    not_taken_by_album: dict[str, JsonRecord] = {}
    for nt in not_taken_refs:
        alb_id = str(nt["albumId"])
        if alb_id not in taken_by_album:
            not_taken_by_album[alb_id] = nt

    seen_work_rel: set[tuple[str, str]] = set()
    best_by_aid_all: dict[str, bool] = {}
    vid_by_aid_all: dict[str, bool] = {}

    for ar in archive_refs:
        rcpt_id = str(ar["receiptId"])
        try:
            rcpt = archive_batch._load_immutable_receipt(archive_batch._receipt_path(app, rcpt_id))
        except archive_batch.ArchiveBatchError as exc:
            raise DeskError(exc.status, "receipt_unreadable", exc.message) from exc
        if isinstance(rcpt.get("created_at"), str) and rcpt["created_at"] > latest_ts:
            latest_ts = rcpt["created_at"]
        copied = rcpt.get("copied_files") or []
        archived_count += len(copied)
        alb_id = str(ar.get("albumId") or "")
        alb_frames: list[str] = []
        for cf in copied:
            if not isinstance(cf, dict):
                continue
            aid = str(cf.get("asset_id") or "")
            sha = str(cf.get("sha256") or "")
            row = scan_rows_by_id.get(aid) or {}
            entry = name_lookup.get(aid) or {}
            is_best = bool(entry.get("tier") == "特别好" or entry.get("best") or row.get("best"))
            is_vid = _is_video_row(row) if row else str(cf.get("original") or "").lower().endswith((".mp4", ".mov", ".m4v"))
            best_by_aid_all[aid] = is_best
            vid_by_aid_all[aid] = is_vid
            f_url = _frame_url(scan_id, aid, sha)
            frames_candidates.append((is_best, aid, f_url))
            alb_frames.append(f_url)

        if alb_id in taken_by_album:
            for take_rcpt in taken_by_album[alb_id]:
                wid = str(take_rcpt["project_id"])
                w_rec = works_map.setdefault(wid, {
                    "id": wid,
                    "title": str(take_rcpt.get("title") or wid),
                    "count": 0,
                    "videoCount": 0,
                    "photoCount": 0,
                    "bestCount": 0,
                    "split": None,
                    "coverFrame": alb_frames[0] if alb_frames else "",
                })
                ws_raw = take_rcpt.get("workspace_path")
                ws_path = Path(ws_raw) if isinstance(ws_raw, str) and ws_raw else None
                items_for_count = take_rcpt.get("items")
                if not isinstance(items_for_count, list):
                    items_for_count = take_rcpt.get("copies") or []
                for placed_item in items_for_count:
                    if not isinstance(placed_item, dict):
                        continue
                    rel = str(placed_item.get("path") or "")
                    if not rel or (wid, rel) in seen_work_rel:
                        continue
                    if ws_path is None or not (ws_path / rel).is_file():
                        continue
                    seen_work_rel.add((wid, rel))
                    item_aid = str(placed_item.get("assetId") or "")
                    orig_aid = part_to_orig_id.get(item_aid, item_aid)
                    is_vid = vid_by_aid_all.get(
                        orig_aid,
                        rel.lower().endswith((".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm")),
                    )
                    is_best = best_by_aid_all.get(orig_aid, False)
                    w_rec["count"] += 1
                    if is_vid:
                        w_rec["videoCount"] += 1
                    else:
                        w_rec["photoCount"] += 1
                    if is_best:
                        w_rec["bestCount"] += 1
                if w_rec["split"] is None and alb_id in splits_by_album:
                    w_rec["split"] = splits_by_album[alb_id]
                if not w_rec["coverFrame"] and alb_frames:
                    w_rec["coverFrame"] = alb_frames[0]
        elif alb_id in not_taken_by_album:
            nt = not_taken_by_album[alb_id]
            not_taken_summary.append({
                "albumId": str(nt.get("albumId") or ""),
                "commitId": str(nt.get("commitId") or ""),
                "title": str(nt.get("title") or ""),
                "count": len(copied),
                "why": str(nt.get("why") or ""),
            })
        else:
            lib_only_count += len(copied)
            for f_url in alb_frames:
                if len(lib_only_frames) < 4:
                    lib_only_frames.append(f_url)

    # Load tier receipt if present (BE-11: corrupt raises 503).
    gone_count = 0
    gone_frames: list[str] = []
    freed_bytes = 0
    if trash_receipt_id:
        t_path = footage_tiers._receipt_path(str(trash_receipt_id), app=app)
        t_rcpt = _read_json_strict(t_path, "receipt_unreadable", "删除回执读不到，无法汇总完成情况。")
        if t_rcpt and t_rcpt.get("status") == "applied":
            if isinstance(t_rcpt.get("createdAt"), str) and t_rcpt["createdAt"] > latest_ts:
                latest_ts = t_rcpt["createdAt"]
            t_res = t_rcpt.get("result") if isinstance(t_rcpt.get("result"), dict) else {}
            if t_rcpt.get("cutMode", "trash") == "trash" and isinstance(t_rcpt.get("trashReceipts"), list):
                active_entries = [e for e in t_rcpt["trashReceipts"] if isinstance(e, dict) and not e.get("restoredAt")]
                gone_count = len(active_entries)
                if active_entries and all(isinstance(e.get("bytes"), (int, float)) for e in active_entries):
                    freed_bytes = sum(int(e["bytes"]) for e in active_entries)
                else:
                    freed_bytes = int(t_res.get("freedBytes") or 0) if active_entries else 0
                gone_ids = [
                    str(e.get("assetId") or (e.get("receipt") or {}).get("media_id") or "")
                    for e in active_entries
                ]
            else:
                freed_bytes = int(t_res.get("freedBytes") or 0)
                gone_ids = list(t_res.get("trashed") or []) if t_rcpt.get("cutMode", "trash") == "trash" else list(t_rcpt.get("skippedAssetIds") or [])
                gone_count = len(gone_ids)
            for gid in gone_ids[:4]:
                if not gid:
                    continue
                row = scan_rows_by_id.get(str(gid)) or {}
                gone_frames.append(_frame_url(scan_id, str(gid), _item_sha(row)))

    frames_candidates.sort(key=lambda item: (not item[0], item[1]))
    top_frames = [{"assetId": aid, "frame": furl} for _, aid, furl in frames_candidates[:8]]
    left_on_desk = len(new_rows)
    total = archived_count + gone_count + left_on_desk

    try:
        base_dt = datetime.fromisoformat(latest_ts.replace("Z", "+00:00")) if latest_ts else datetime.now(timezone.utc)
    except ValueError:
        base_dt = datetime.now(timezone.utc)
    until_iso = (base_dt + timedelta(days=30)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    undo_run_id = (
        str(apply_all_journal.get("runId"))
        if isinstance(apply_all_journal, dict) and apply_all_journal.get("state") == "done" and apply_all_journal.get("runId")
        else None
    )

    return {
        "total": total,
        "archived": archived_count,
        "freedBytes": freed_bytes,
        "cutMode": cut_mode,
        "leftOnDesk": left_on_desk,
        "frames": top_frames,
        "works": list(works_map.values()),
        "libraryOnly": {"count": lib_only_count, "frames": lib_only_frames},
        "gone": {"count": gone_count, "frames": gone_frames},
        "notTaken": not_taken_summary,
        "undo": {"runId": undo_run_id, "until": until_iso},
    }


def _public_apply_all_run(journal: JsonRecord | None) -> JsonRecord | None:
    if not isinstance(journal, dict):
        return None
    if journal.get("state") == "undone":
        return None
    return {
        "runId": journal.get("runId"),
        "state": journal.get("state"),
        "cutMode": journal.get("cutMode"),
        "steps": journal.get("steps"),
        "revertedSteps": list(journal.get("revertedSteps") or []),
        "updatedAt": journal.get("updatedAt"),
    }


def _filter_new_rows(
    all_rows: list[JsonRecord],
    handled_shas: set[str],
    handled_ids: set[str],
) -> tuple[int, list[JsonRecord], int, dict[str, JsonRecord]]:
    """Partition scan rows into already-handled count, new rows, unreadable count, and keepers."""
    handled_keeper_by_sha: dict[str, JsonRecord] = {}
    for row in all_rows:
        aid = _item_asset_id(row)
        sha = _item_sha(row)
        if aid and aid in handled_ids and sha:
            handled_keeper_by_sha.setdefault(sha, row)

    already_count = 0
    new_rows: list[JsonRecord] = []
    unreadable_count = 0
    for row in all_rows:
        sha = _item_sha(row)
        aid = _item_asset_id(row)
        is_direct = bool(aid and aid in handled_ids)
        is_sha_only = bool(sha and sha in handled_shas and not is_direct)
        has_distinct_handled_keeper = (
            is_sha_only
            and sha in handled_keeper_by_sha
            and _item_asset_id(handled_keeper_by_sha[sha]) != aid
        )
        if is_direct or (is_sha_only and not has_distinct_handled_keeper):
            already_count += 1
            continue
        if _is_unreadable_row(row):
            unreadable_count += 1
        new_rows.append(row)
    return already_count, new_rows, unreadable_count, handled_keeper_by_sha


def _dir_entries_sig(folder: Path) -> tuple[JsonValue, ...] | None:
    try:
        items: list[tuple[str, int, int]] = []
        with os.scandir(folder) as entries:
            for entry in entries:
                if not entry.name.endswith(".json"):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                items.append((entry.name, int(st.st_mtime_ns), int(st.st_size)))
        items.sort()
        return tuple(items)
    except FileNotFoundError:
        return ()
    except OSError:
        return None


def _pending_fingerprint(
    app: StudioApplication, root: Path, sd: Path
) -> tuple[JsonValue, bool] | None:
    """Return (mtime_signature, has_any_candidate) without reading file contents or hashing."""
    scan_sig: list[tuple[str, int, int]] = []
    state_sig: list[tuple[str, int, int]] = []
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                name = entry.name
                is_scan = bool(_SCAN_JSON_RE.match(name))
                is_state = not is_scan and bool(_STATE_JSON_RE.match(name))
                if not is_scan and not is_state:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                sig = (name, int(st.st_mtime_ns), int(st.st_size))
                if is_scan:
                    scan_sig.append(sig)
                else:
                    state_sig.append(sig)
    except FileNotFoundError:
        scan_sig = []
        state_sig = []
    except OSError:
        return None
    scan_sig.sort()
    state_sig.sort()

    jobs_sig = _dir_entries_sig(sd / "desk-jobs")
    if jobs_sig is None:
        return None
    has_candidate = bool(scan_sig or jobs_sig)
    if not has_candidate:
        return ((), (), (), (), ()), False

    idx_path = _index_path(app)
    idx_sig = _stat_sig(idx_path) if idx_path is not None else ("none", -1, -1)
    skips_sig = _stat_sig(sd / "tier-skips.json")
    receipts_sig = _dir_entries_sig(sd / "receipts")
    tiers_sig = _dir_entries_sig(sd / "tier-receipts")
    if None in (idx_sig, skips_sig, receipts_sig, tiers_sig):
        return None
    return (
        tuple(scan_sig),
        tuple(state_sig),
        jobs_sig,
        (idx_sig, skips_sig, receipts_sig, tiers_sig),
    ), True


def cached_inbox_pending(app: StudioApplication) -> tuple[bool, bool]:
    """Return (has_new_inbox_items, unreadable) using mtime caching; never scans raw media or hashes."""
    from studio.inbox_manifest import latest_active_scan_id, load_partial_scan

    try:
        root = staging_root()
    except (ValueError, OSError):
        return False, True

    sd = _state_dir(app)
    scan_loader = getattr(app, "scan_loader", None)
    use_cache = not callable(scan_loader)
    cache_key = (str(root), str(sd))
    fingerprint: JsonValue = None
    if use_cache:
        fp_info = _pending_fingerprint(app, root, sd)
        if fp_info is None:
            return False, True
        fingerprint, has_candidate = fp_info
        if not has_candidate:
            with _PENDING_CACHE_LOCK:
                _PENDING_CACHE[cache_key] = (fingerprint, (False, False))
            return False, False
        with _PENDING_CACHE_LOCK:
            cached = _PENDING_CACHE.get(cache_key)
            if cached is not None and cached[0] == fingerprint:
                return cached[1]

    try:
        scan_id = latest_active_scan_id(app)
        if scan_id is None:
            result = (False, False)
        else:
            scan = scan_loader(scan_id) if callable(scan_loader) else load_scan(scan_id)
            if scan is None and not callable(scan_loader):
                scan = load_partial_scan(app, scan_id)
            if not isinstance(scan, dict) or not isinstance(scan.get("items"), list):
                result = (False, True)
            else:
                handled_shas, handled_ids = _handled_identities(app)
                all_rows = [
                    row for row in scan["items"]
                    if isinstance(row, dict) and row.get("media_type") != "metadata"
                ]
                _already, new_rows, _unreadable, _keepers = _filter_new_rows(
                    all_rows, handled_shas, handled_ids
                )
                result = (len(new_rows) > 0, False)
    except (DeskError, OSError, ValueError, TypeError, UnicodeDecodeError):
        result = (False, True)

    if use_cache and fingerprint is not None:
        with _PENDING_CACHE_LOCK:
            _PENDING_CACHE[cache_key] = (fingerprint, result)
    return result


def read_desk(
    app: StudioApplication,
    *,
    scan_id: str | None = None,
    job_id: str | None = None,
    plan_id: str | None = None,
) -> JsonRecord:
    """Assemble the complete inbox desk view in one read-only call (no raw media I/O)."""
    if scan_id is None and job_id is None and plan_id is None:
        from studio.inbox_manifest import latest_active_scan_id
        try:
            scan_id = latest_active_scan_id(app)
        except (ValueError, OSError) as exc:
            raise DeskError(503, "scan_unreadable", "扫描清单读不到，原来的文件没有动。") from exc
        if scan_id is None:
            raise DeskError(404, "batch_missing", "还没有整理过素材。")
    resolved_scan_id, scan, resolved_plan_id, name_plan = _resolve_scan_and_plan(
        app, scan_id=scan_id, job_id=job_id, plan_id=plan_id
    )
    _, state = _load_desk_state(resolved_plan_id, resolved_scan_id)
    try:
        usage_map = _cached_assets_in_use(app)
    except project_usage.UsageUnreadable as exc:
        raise DeskError(exc.status, exc.code, exc.message) from exc

    handled_shas, handled_ids = _handled_identities(app)
    all_rows = [
        row for row in scan["items"]
        if isinstance(row, dict) and row.get("media_type") != "metadata"
    ]
    already_count, new_rows, unreadable_count, handled_keeper_by_sha = _filter_new_rows(
        all_rows, handled_shas, handled_ids
    )

    cut_mode = _resolve_cut_mode_for_scan(scan, new_rows)
    source_label = _resolve_source_label(scan, new_rows, cut_mode)
    naming, review_recovery, reviewed_ids = _build_naming_and_recovery(
        app, resolved_plan_id, name_plan, new_rows
    )
    name_lookup = _build_name_lookup(name_plan)

    # While naming is running, only reviewed items enter the 3 lanes; counts.total stays full.
    lane_rows = (
        [r for r in new_rows if _item_asset_id(r) in reviewed_ids]
        if reviewed_ids is not None
        else new_rows
    )

    kept_ids = {str(x) for x in (state.get("keptIds") or [])}
    answers = state.get("answers") if isinstance(state.get("answers"), dict) else {}
    overrides = state.get("albumOverrides") if isinstance(state.get("albumOverrides"), dict) else {}

    lane_shas = [_item_sha(r) for r in lane_rows if _item_sha(r)]
    judgment_bundle = photo_judgment.load_judgments(media_root=local_media_root(), sha256s=lane_shas)
    judgments_by_sha = judgment_bundle["bySha256"]
    judgment_unreadable_count = int(judgment_bundle["unreadableCount"])
    defect_warnings: dict[str, str] = {}

    # Priority 1: cut (excluding kept, in-use, and folder-sourced record-only suggestions).
    cut_map = _classify_cuts(
        lane_rows,
        usage_map,
        name_lookup=name_lookup,
        extra_keepers=handled_keeper_by_sha,
        judgments_by_sha=judgments_by_sha,
        kept_ids=kept_ids,
        defect_warnings=defect_warnings,
    )
    cut_ids = {aid for aid in cut_map if aid not in kept_ids}

    # Priority 2: ask (excluding cut & kept).
    questions, asset_qids = _build_questions(
        resolved_scan_id,
        lane_rows,
        cut_ids,
        kept_ids,
        name_plan,
        name_lookup,
        answers,
        question_registry=state.get("questionRegistry"),
        next_question_no=int(state.get("nextQuestionNo") or 1),
    )
    ask_ids = {
        aid for aid, qids in asset_qids.items()
        if any(qid not in answers for qid in qids) and not state.get("askComplete")
    }

    # Priority 3: put (everything else in lane_rows — strictly mutually exclusive).
    put_rows: list[JsonRecord] = []
    cut_items: list[JsonRecord] = []
    for row in lane_rows:
        aid = _item_asset_id(row)
        sha = _item_sha(row)
        if aid in cut_ids:
            info = cut_map[aid]
            c_item: JsonRecord = {
                "assetId": aid,
                "reasonCode": info["reasonCode"],
                "reasonLabel": info["reasonLabel"],
                "detail": info["detail"],
                "look": info["look"],
                "bytes": info["bytes"],
                "kept": False,
                "frame": _frame_url(resolved_scan_id, aid, sha),
                "clipUrl": _clip_url(resolved_scan_id, aid),
            }
            if info.get("keepAssetId"):
                c_item["keepAssetId"] = info["keepAssetId"]
            if info.get("keepSha256"):
                c_item["keepSha256"] = info["keepSha256"]
            cut_items.append(c_item)
        elif aid in ask_ids:
            continue
        else:
            put_rows.append(row)

    # Also include explicitly answered toldGroups (missing place/date answers stay put-only).
    told_groups: list[JsonRecord] = []
    for q in questions:
        qid = q["id"]
        if q["kind"] in ("day", "date") and (qid in answers or state.get("askComplete")):
            told_groups.append({
                "questionId": qid,
                "questionNo": q["no"],
                "label": q["shortName"],
                "summary": "已按回答记录" if qid in answers else "没写地点或日期",
                "count": q["fileCount"],
                "frames": list(q["frames"][:3]),
                "assetIds": list(q["assetIds"]),
            })

    work_options, work_opts_err = _work_options_with_error(app)
    index_hints, hints_err = _index_project_hints_with_error(app)
    work_options_error = "；".join(e for e in (work_opts_err, hints_err) if e) or None
    albums = _build_albums(
        resolved_scan_id,
        put_rows,
        name_lookup,
        overrides,
        work_options,
        usage_map,
        album_registry=state.get("albumRegistry"),
        index_hints=index_hints,
        judgments_by_sha=judgments_by_sha,
        kept_ids=kept_ids,
        defect_warnings=defect_warnings,
    )

    pile: list[JsonRecord] = []
    for row in lane_rows:
        aid = _item_asset_id(row)
        if aid in cut_ids:
            continue
        entry = name_lookup.get(aid) or {}
        sha = _item_sha(row)
        judgment = judgments_by_sha.get(sha.lower()) if sha else None
        locked = _resolve_locked_tier(row, entry, judgment, kept_ids)
        eff_tier = (locked or {}).get("tier") or entry.get("tier")
        eff_reason = (locked or {}).get("tierReason") if locked is not None else entry.get("tierReason")
        eff_by = (locked or {}).get("tierBy") or entry.get("tierBy")
        pile_item: JsonRecord = {
            "assetId": aid,
            "frame": _frame_url(resolved_scan_id, aid, sha),
            "clipUrl": _clip_url(resolved_scan_id, aid),
            "date": _item_date(row, entry),
            "autoDate": _format_iso_date(_item_auto_date(row)),
            "time": str(entry.get("time") or ""),
            "place": _item_place(row, entry),
            "event": str(entry.get("event") or ""),
            "what": str(entry.get("picture") or (judgment or {}).get("picture") or row.get("what") or aid),
            "seq": str(entry.get("seq") or "01"),
            "manualSeq": entry.get("manualSeq"),
            "autoSeq": str(entry.get("autoSeq") or entry.get("seq") or "01"),
            "ext": _item_ext(row),
            "scene": str(entry.get("scene") or ""),
            "tags": list(entry.get("tags") or []),
        }
        if eff_tier in footage_tiers.VALID_TIERS:
            pile_item["tier"] = eff_tier
            pile_item["tierReason"] = str(eff_reason or "")
            if eff_by:
                pile_item["tierBy"] = str(eff_by)
        if locked is not None and locked.get("sourceKind") == photo_judgment.SOURCE_KIND_FOLDER and eff_tier == footage_tiers.TIER_CUT:
            pile_item["judgeSourceKind"] = photo_judgment.SOURCE_KIND_FOLDER
            pile_item["deleteRequiresConfirm"] = True
        pile.append(pile_item)
        if len(pile) >= 12:
            break

    clean_box = _build_clean_box(app, usage_map, scan_id=resolved_scan_id)
    gone_items, gone_error = _build_gone_items_with_error(app, resolved_scan_id)
    apply_all_journal = _read_json_optional(_apply_all_path(resolved_plan_id))
    commits = state.get("commits") if isinstance(state.get("commits"), list) else []
    last_commit: JsonRecord | None = None
    if commits and isinstance(commits[-1], dict):
        lc = commits[-1]
        last_commit = {
            "commitId": str(lc.get("commitId") or ""),
            "archivedCount": sum(
                int(r.get("archivedCount") or 0)
                for r in (lc.get("archiveReceipts") or [])
                if isinstance(r, dict)
            ),
            "notSplit": list(lc.get("notSplit") or []),
            "notTaken": list(lc.get("notTaken") or []),
        }

    ask_count = len(ask_ids)
    put_count = len(put_rows)
    cut_count = len(cut_items)
    total_count = len(new_rows)
    cut_bytes = sum(int(item.get("bytes") or 0) for item in cut_items)
    said_count = sum(1 for q in questions if q["id"] in answers)
    lanes = dict(state.get("lanes") or {"ask": "todo", "put": "todo", "cut": "todo"})
    if lanes.get("cut") == "done" and cut_mode == "trash" and state.get("trashReceiptId"):
        t_path = footage_tiers._receipt_path(str(state["trashReceiptId"]), app=app)
        t_rcpt = _read_json_optional(t_path)
        if isinstance(t_rcpt, dict) and t_rcpt.get("status") == "undone":
            lanes["cut"] = "todo"
    if ask_count == 0 and (lane_rows or new_rows or already_count > 0):
        lanes["ask"] = "done"

    reading = _build_reading(app, resolved_scan_id, scan, len(all_rows))
    reading_incomplete = bool(reading and reading["state"] in ("stopped", "disconnected"))
    scan_rows_by_id = {_item_asset_id(r): r for r in all_rows if _item_asset_id(r)}
    done_summary = None if reading_incomplete else _build_done_summary(
        app,
        resolved_scan_id,
        state,
        lanes,
        new_rows,
        cut_mode,
        ask_count,
        put_count,
        cut_count,
        apply_all_journal,
        name_lookup,
        scan_rows_by_id,
    )

    archived_done_total = sum(
        int(r.get("archivedCount") or 0)
        for r in (state.get("archiveReceipts") or [])
        if isinstance(r, dict)
    )
    tier_gone_count = int((done_summary or {}).get("gone", {}).get("count") or 0)

    desk_payload = {
        "scanId": resolved_scan_id,
        "planId": resolved_plan_id,
        "revision": int(state.get("revision") or 0),
        "sourceLabel": source_label,
        "cutMode": cut_mode,
        "naming": naming,
        "reading": reading,
        "counts": {
            "total": total_count,
            "already": already_count,
            "ask": ask_count,
            "put": put_count,
            "cut": cut_count,
            "ready": put_count,
            "said": said_count,
            "putDone": archived_done_total,
            "gone": max(len(gone_items), tier_gone_count),
            "kept": len(kept_ids & {_item_asset_id(r) for r in new_rows}),
            "works": len(albums),
            "cutBytes": cut_bytes,
            "cleanCount": clean_box["totalCount"],
            "cleanBytes": clean_box["totalBytes"],
            "goneRecentCount": len(gone_items),
            "unreadable": unreadable_count,
            "judgmentUnreadable": judgment_unreadable_count,
            "incomplete": bool(scan.get("incomplete")) or reading_incomplete,
        },
        "judgmentUnreadableCount": judgment_unreadable_count,
        "lanes": lanes,
        "pile": pile,
        "questions": questions,
        "albums": albums,
        "toldGroups": told_groups,
        "cutItems": cut_items,
        "cleanBox": clean_box,
        "goneItems": gone_items,
        "topicHint": _build_topic_hint(app, albums),
        "reviewRecovery": review_recovery,
        "applyAllRun": _public_apply_all_run(apply_all_journal),
        "doneSummary": done_summary,
        "lastCommit": last_commit,
    }
    if work_options_error is not None:
        desk_payload["workOptionsError"] = work_options_error
    if gone_error is not None:
        desk_payload["goneError"] = gone_error
    return desk_payload


def _bump_and_save(path: Path, state: JsonRecord) -> None:
    state["revision"] = int(state.get("revision") or 0) + 1
    state["updatedAt"] = _now_iso()
    _save_json(path, state)


def _sync_flat_receipts(state: JsonRecord) -> None:
    commits = state.get("commits") if isinstance(state.get("commits"), list) else []
    flat_archive: list[JsonRecord] = []
    flat_split: list[JsonRecord] = []
    flat_take: list[JsonRecord] = []
    for entry in commits:
        if not isinstance(entry, dict):
            continue
        flat_archive.extend(entry.get("archiveReceipts") or [])
        flat_split.extend(entry.get("splitReceipts") or [])
        flat_take.extend(entry.get("takeReceipts") or [])
    state["archiveReceipts"] = flat_archive
    state["splitReceipts"] = flat_split
    state["takeReceipts"] = flat_take


def _ensure_commits_list(state: JsonRecord) -> list[JsonRecord]:
    commits = state.get("commits")
    if not isinstance(commits, list):
        commits = []
    # Migrate any legacy flat receipts into a synthetic commit round if commits is empty.
    if not commits and (state.get("archiveReceipts") or state.get("splitReceipts")):
        commits = [{
            "commitId": "legacy-commit",
            "archiveReceipts": list(state.get("archiveReceipts") or []),
            "splitReceipts": list(state.get("splitReceipts") or []),
            "notSplit": [],
            "takeReceipts": list(state.get("takeReceipts") or []),
            "takeKeys": {},
            "createdWorks": {},
            "notTaken": [],
            "createdAt": state.get("updatedAt") or _now_iso(),
        }]
    state["commits"] = commits
    return commits


def _resolve_work_override_in_state(state: JsonRecord, pending_id: str, real_work: dict[str, str]) -> bool:
    overrides = dict(state.get("albumOverrides") or {})
    changed = False
    for alb_id, raw_ov in list(overrides.items()):
        if not isinstance(raw_ov, dict):
            continue
        tw = raw_ov.get("toWork")
        if isinstance(tw, dict) and str(tw.get("id") or "") == pending_id:
            updated_ov = dict(raw_ov)
            updated_ov["toWork"] = {"id": str(real_work["id"]), "title": str(real_work["title"])}
            overrides[alb_id] = updated_ov
            changed = True
    if changed:
        state["albumOverrides"] = overrides
    return changed


def _revert_created_works_in_state(state: JsonRecord, reverted_works: list[dict[str, str]]) -> bool:
    if not reverted_works:
        return False
    overrides = dict(state.get("albumOverrides") or {})
    by_real_id = {str(w["id"]): w for w in reverted_works if w.get("id") and w.get("pendingId")}
    changed = False
    for alb_id, raw_ov in list(overrides.items()):
        if not isinstance(raw_ov, dict):
            continue
        tw = raw_ov.get("toWork")
        if isinstance(tw, dict) and str(tw.get("id") or "") in by_real_id:
            info = by_real_id[str(tw["id"])]
            updated_ov = dict(raw_ov)
            updated_ov["toWork"] = {
                "id": str(info["pendingId"]),
                "title": str(info["title"]),
                "isNew": True,
            }
            overrides[alb_id] = updated_ov
            changed = True
    if changed:
        state["albumOverrides"] = overrides
    return changed


def _upsert_not_taken(not_taken: list[dict[str, str]], album_id: str, title: str, why: str) -> None:
    not_taken[:] = [entry for entry in not_taken if str(entry.get("albumId") or "") != album_id]
    not_taken.append({"albumId": album_id, "title": title, "why": why})


def _clear_not_taken(not_taken: list[dict[str, str]], album_id: str) -> None:
    not_taken[:] = [entry for entry in not_taken if str(entry.get("albumId") or "") != album_id]


def _take_items_from_receipts(
    app: StudioApplication,
    arch_entry: JsonRecord,
    split_rcpts: list[JsonRecord],
) -> list[JsonRecord]:
    alb_id = str(arch_entry.get("albumId") or "")
    rcpt_id = str(arch_entry.get("receiptId") or "")
    if not rcpt_id:
        return []
    try:
        arch_rcpt = archive_batch._load_immutable_receipt(archive_batch._receipt_path(app, rcpt_id))
    except archive_batch.ArchiveBatchError as exc:
        raise DeskError(exc.status, "receipt_unreadable", exc.message) from exc
    except (OSError, ValueError, TypeError) as exc:
        raise DeskError(503, "receipt_unreadable", "归档回执读不到，先没放进作品。") from exc

    split_parts_by_orig_id: dict[str, list[str]] = {}
    for sr in split_rcpts:
        if not isinstance(sr, dict) or str(sr.get("albumId") or "") != alb_id:
            continue
        part_ids = [str(pid) for pid in (sr.get("partAssetIds") or []) if pid]
        if not part_ids and sr.get("receiptId"):
            s_path = split_long_video._receipt_path(str(sr["receiptId"]), app=app)
            s_rcpt = _read_json_strict(s_path, "receipt_unreadable", "切分回执读不到，没法确认分段。")
            if isinstance(s_rcpt, dict):
                part_ids = [
                    str(p["assetId"])
                    for p in (s_rcpt.get("parts") or [])
                    if isinstance(p, dict) and p.get("assetId")
                ]
        if part_ids:
            orig_id = str(sr.get("assetId") or "")
            if orig_id:
                split_parts_by_orig_id[orig_id] = part_ids
                split_parts_by_orig_id[archive_batch._safe_asset_id(orig_id)] = part_ids

    items: list[JsonRecord] = []
    for cf in arch_rcpt.get("copied_files") or []:
        if not isinstance(cf, dict):
            continue
        aid = str(cf.get("asset_id") or "")
        if not aid:
            continue
        if aid in split_parts_by_orig_id:
            for part_aid in split_parts_by_orig_id[aid]:
                items.append({"assetId": part_aid})
        else:
            items.append({"assetId": aid})
    return items


def _snapshot_long_videos(album: JsonRecord) -> list[JsonRecord]:
    snaps: list[JsonRecord] = []
    for lv in album.get("longVideos") or []:
        if not isinstance(lv, dict) or not lv.get("assetId"):
            continue
        snaps.append({
            "assetId": str(lv["assetId"]),
            "title": str(lv.get("title") or lv["assetId"]),
            "mode": lv.get("mode"),
            "state": lv.get("state"),
            "blockedReason": lv.get("blockedReason"),
            "ranges": [dict(r) for r in (lv.get("ranges") or []) if isinstance(r, dict)],
        })
    return snaps


def _long_video_needs_split(lv: JsonRecord) -> bool:
    return lv.get("mode") == "cut" or lv.get("state") in ("blocked", "no_cuts")


def _recover_existing_split_receipt(
    app: StudioApplication,
    long_aid: str,
    *,
    plan_id: str,
    split_key: str,
    archived_path: Path | None,
) -> JsonRecord | None:
    """Recognize either an interrupted split journal or an already-completed split receipt on disk."""
    recovered = split_long_video.recover_split_journal(long_aid, app=app)
    if recovered is not None:
        return recovered
    j_path = split_long_video._journal_path(long_aid, app=app)
    if not j_path.exists() and not j_path.is_symlink():
        return None
    try:
        journal = json.loads(j_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(journal, dict) or journal.get("phase") != "completed":
        return None
    rcpt_id = str(journal.get("receiptId") or "")
    if not rcpt_id:
        return None
    r_path = split_long_video._receipt_path(rcpt_id, app=app)
    try:
        receipt = json.loads(r_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(receipt, dict) or receipt.get("status") != "completed":
        return None
    key_match = bool(split_key and receipt.get("key") == split_key)
    path_match = False
    if archived_path is not None and receipt.get("originalPath") and (not plan_id or receipt.get("planId") == plan_id):
        try:
            path_match = Path(str(receipt["originalPath"])).resolve() == archived_path.resolve()
        except OSError:
            path_match = receipt.get("originalPath") == str(archived_path)
    if not (key_match or path_match):
        return None
    return {
        "receiptId": rcpt_id,
        "parts": list(receipt.get("parts") or []),
        "skipped": False,
        "recovered": True,
    }


def _entry_needs_processing(
    entry: JsonRecord,
    done_split_ids: set[str],
    recorded_not_split_ids: set[str],
    done_take_albums: set[str],
    take_keys: dict[str, str],
    not_taken_ids: set[str],
    *,
    include_not_taken: bool = True,
) -> bool:
    alb_id = str(entry.get("albumId") or "")
    if not alb_id:
        return False
    for lv in entry.get("longVideos") or []:
        if not isinstance(lv, dict) or not lv.get("assetId"):
            continue
        lid = str(lv["assetId"])
        if _long_video_needs_split(lv) and lid not in done_split_ids and lid not in recorded_not_split_ids:
            return True
    if alb_id in take_keys:
        return True
    nxt = entry.get("next")
    if nxt == "split":
        return True
    has_to_work = isinstance(entry.get("toWork"), dict) and bool(entry["toWork"].get("id"))
    if nxt == "take":
        if alb_id in done_take_albums or not has_to_work:
            return False
        return include_not_taken or alb_id not in not_taken_ids
    if nxt == "done":
        return False
    # Legacy archive entry without "next": only take if toWork is set and not already taken.
    if has_to_work and alb_id not in done_take_albums:
        return include_not_taken or alb_id not in not_taken_ids
    return False


def _run_entry_split_phase(
    app: StudioApplication,
    entry: JsonRecord,
    *,
    plan_id: str,
    batch_key: str,
    ask_id: str | None,
    usage_map: dict[str, list[str]],
    split_receipts: list[JsonRecord],
    not_split: list[JsonRecord],
    done_split_ids: set[str],
    recorded_not_split_ids: set[str],
    done_take_albums: set[str],
    on_progress: Callable[..., None] | None = None,
) -> None:
    album_id = str(entry.get("albumId") or "")
    eff_plan_id = str(entry.get("planId") or plan_id)
    eff_batch_key = str(entry.get("batchKey") or batch_key)
    in_use_fn = lambda aid: aid in usage_map

    for long_info in (entry.get("longVideos") or []):
        if not isinstance(long_info, dict) or not long_info.get("assetId"):
            continue
        long_aid = str(long_info["assetId"])
        lv_state = long_info.get("state")
        lv_mode = long_info.get("mode")
        if lv_mode != "cut" and lv_state not in ("blocked", "no_cuts"):
            continue
        if long_aid in done_split_ids:
            continue
        if lv_state == "blocked" or long_aid in usage_map:
            if long_aid not in recorded_not_split_ids:
                not_split.append({"assetId": long_aid, "why": "作品在用，先整段入库"})
                recorded_not_split_ids.add(long_aid)
                if callable(on_progress):
                    on_progress()
            continue
        if lv_state == "no_cuts":
            if long_aid not in recorded_not_split_ids:
                not_split.append({"assetId": long_aid, "why": str(long_info.get("blockedReason") or "AI 还没看过这条，先整段入库")})
                recorded_not_split_ids.add(long_aid)
                if callable(on_progress):
                    on_progress()
            continue
        archived_path = _find_archived_copy_path(app, entry["receiptId"], long_aid)
        split_key = f"{eff_batch_key}-split-{long_aid}"
        try:
            recovered = _recover_existing_split_receipt(
                app,
                long_aid,
                plan_id=eff_plan_id,
                split_key=split_key,
                archived_path=archived_path,
            )
        except split_long_video.SplitLongVideoError as exc:
            if long_aid not in recorded_not_split_ids:
                not_split.append({"assetId": long_aid, "why": exc.message})
                recorded_not_split_ids.add(long_aid)
            if callable(on_progress):
                on_progress()
            continue
        if recovered and recovered.get("receiptId"):
            part_ids = [
                str(p["assetId"])
                for p in (recovered.get("parts") or [])
                if isinstance(p, dict) and p.get("assetId")
            ]
            split_receipts.append({
                "albumId": album_id,
                "assetId": long_aid,
                "receiptId": recovered["receiptId"],
                "title": str(long_info.get("title") or long_aid),
                "parts": len(recovered.get("parts") or []),
                "partAssetIds": part_ids,
            })
            done_split_ids.add(long_aid)
            not_split[:] = [n for n in not_split if str(n.get("assetId") or "") != long_aid]
            recorded_not_split_ids.discard(long_aid)
            if callable(on_progress):
                on_progress()
            continue

        ranges = long_info.get("ranges") or []
        if archived_path is None:
            if long_aid not in recorded_not_split_ids:
                not_split.append({"assetId": long_aid, "why": "归档回执里没找到这份长视频，先整段入库"})
                recorded_not_split_ids.add(long_aid)
        elif not archived_path.is_file():
            if long_aid not in recorded_not_split_ids:
                not_split.append({"assetId": long_aid, "why": "归档里没找到这份长视频副本，先整段入库"})
                recorded_not_split_ids.add(long_aid)
        elif not ranges:
            if long_aid not in recorded_not_split_ids:
                not_split.append({"assetId": long_aid, "why": "还没有切点，先整段入库"})
                recorded_not_split_ids.add(long_aid)
        else:
            try:
                sres = split_long_video.split_long_video(
                    archived_path,
                    ranges,
                    asset_id=long_aid,
                    plan_id=eff_plan_id,
                    key=split_key,
                    ask_id=ask_id,
                    in_use_checker=in_use_fn,
                    app=app,
                )
            except split_long_video.SplitLongVideoError as exc:
                if long_aid not in recorded_not_split_ids:
                    not_split.append({"assetId": long_aid, "why": exc.message})
                    recorded_not_split_ids.add(long_aid)
                if callable(on_progress):
                    on_progress()
                continue
            if sres.get("receiptId"):
                part_ids = [
                    str(p["assetId"])
                    for p in (sres.get("parts") or [])
                    if isinstance(p, dict) and p.get("assetId")
                ]
                split_receipts.append({
                    "albumId": album_id,
                    "assetId": long_aid,
                    "receiptId": sres["receiptId"],
                    "title": str(long_info.get("title") or long_aid),
                    "parts": len(sres.get("parts") or ranges),
                    "partAssetIds": part_ids,
                })
                done_split_ids.add(long_aid)
                not_split[:] = [n for n in not_split if str(n.get("assetId") or "") != long_aid]
                recorded_not_split_ids.discard(long_aid)
            elif sres.get("skipped"):
                if long_aid not in recorded_not_split_ids:
                    not_split.append({"assetId": long_aid, "why": "按设置保留整段"})
                    recorded_not_split_ids.add(long_aid)
        if callable(on_progress):
            on_progress()

    has_to_work = isinstance(entry.get("toWork"), dict) and bool(entry["toWork"].get("id"))
    entry["next"] = "take" if (has_to_work and album_id not in done_take_albums) else "done"
    if callable(on_progress):
        on_progress()


def _take_album_into_work(
    app: StudioApplication,
    arch_entry: JsonRecord,
    split_rcpts: list[JsonRecord],
    created_works: dict[str, JsonRecord],
    take_keys: dict[str, str],
    take_receipts: list[JsonRecord],
    not_taken: list[dict[str, str]],
    *,
    base_key: str,
    ask_id: str | None = None,
    on_progress: Callable[..., None] | None = None,
    on_work_resolved: Callable[..., None] | None = None,
) -> None:
    alb_id = str(arch_entry.get("albumId") or "")
    to_work = arch_entry.get("toWork")
    if not isinstance(to_work, dict) or not to_work.get("id"):
        arch_entry["next"] = "done"
        if callable(on_progress):
            on_progress()
        return
    if any(isinstance(tr, dict) and str(tr.get("albumId") or "") == alb_id for tr in take_receipts):
        arch_entry["next"] = "done"
        if callable(on_progress):
            on_progress()
        return

    raw_work_title = str(to_work.get("title") or to_work["id"])
    try:
        items = _take_items_from_receipts(app, arch_entry, split_rcpts)
    except (DeskError, archive_batch.ArchiveBatchError, OSError, ValueError, TypeError) as exc:
        why = (
            exc.message
            if hasattr(exc, "message") and exc.message
            else (str(exc).strip() or "归档或切分回执读不到，先没放进作品。")
        )
        _upsert_not_taken(not_taken, alb_id, raw_work_title, why)
        arch_entry["next"] = "take"
        if callable(on_progress):
            on_progress()
        return
    if not items:
        _clear_not_taken(not_taken, alb_id)
        take_keys.pop(alb_id, None)
        arch_entry["next"] = "done"
        if callable(on_progress):
            on_progress()
        return

    if _is_pending_new_work(to_work):
        pending_id = str(to_work["id"])
        if pending_id in created_works and isinstance(created_works[pending_id], dict):
            existing = created_works[pending_id]
            real_work = {"id": str(existing["id"]), "title": str(existing["title"])}
            alb_ids = list(existing.get("albumIds") or [])
            if alb_id not in alb_ids:
                alb_ids.append(alb_id)
                existing["albumIds"] = alb_ids
        else:
            try:
                created = take_assets.new_work(app, raw_work_title)
            except take_assets.TakeAssetsError as exc:
                _upsert_not_taken(not_taken, alb_id, raw_work_title, exc.message)
                arch_entry["next"] = "take"
                if callable(on_progress):
                    on_progress()
                return
            real_work = {"id": str(created["id"]), "title": str(created["title"])}
            created_works[pending_id] = {
                "id": real_work["id"],
                "title": real_work["title"],
                "pendingId": pending_id,
                "albumIds": [alb_id],
            }
        arch_entry["toWork"] = dict(real_work)
        if callable(on_work_resolved):
            on_work_resolved(pending_id, real_work)
        if callable(on_progress):
            on_progress()
    else:
        real_work = {"id": str(to_work["id"]), "title": raw_work_title}

    # Persist take key BEFORE invoking take_assets so interruption can resume or cancel_take cleanly.
    take_key = take_keys.get(alb_id) or f"{base_key}-take-{alb_id}"
    take_keys[alb_id] = take_key
    arch_entry["next"] = "take"
    if callable(on_progress):
        on_progress()

    try:
        tres = take_assets.take_assets(
            app,
            real_work["id"],
            items,
            key=take_key,
            ask_id=ask_id,
        )
    except take_assets.TakeAssetsError as exc:
        _upsert_not_taken(not_taken, alb_id, real_work["title"], exc.message)
        arch_entry["next"] = "take"
        if callable(on_progress):
            on_progress()
        return

    _clear_not_taken(not_taken, alb_id)
    take_keys.pop(alb_id, None)
    take_receipts.append({
        "albumId": alb_id,
        "projectId": str(tres["projectId"]),
        "title": str(tres["title"]),
        "receiptId": str(tres["receiptId"]),
        "key": take_key,
    })
    arch_entry["next"] = "done"
    if callable(on_progress):
        on_progress()


def _commit_albums(
    app: StudioApplication,
    scan_id: str,
    plan_id: str,
    desk: JsonRecord,
    state: JsonRecord,
    usage_map: dict[str, list[str]],
    *,
    mode: Literal["name", "keep"] = "name",
    key: str = "",
    ask_id: str | None = None,
    already_done_receipts: list[JsonRecord] | None = None,
    already_done_splits: list[JsonRecord] | None = None,
    already_done_not_split: list[JsonRecord] | None = None,
    already_done_takes: list[JsonRecord] | None = None,
    already_done_not_taken: list[dict[str, str]] | None = None,
    already_done_created_works: dict[str, JsonRecord] | None = None,
    already_done_take_keys: dict[str, str] | None = None,
    on_progress: Callable[..., None] | None = None,
    on_work_resolved: Callable[..., None] | None = None,
) -> tuple[
    list[JsonRecord],
    list[JsonRecord],
    list[JsonRecord],
    list[JsonRecord],
    list[dict[str, str]],
    dict[str, JsonRecord],
    dict[str, str],
]:
    """Process checked albums one by one: archive -> split -> take into work, persisting each step."""
    name_plan = _load_plan_fresh(plan_id)
    if name_plan is None:
        raise DeskError(404, "plan_missing", "找不到这次改名计划，没有入库任何文件。")
    plan_rev = int(name_plan.get("revision") or 1)
    cut_ids = {item["assetId"] for item in desk["cutItems"]}
    kept_ids = {str(x) for x in (state.get("keptIds") or [])}
    archive_receipts: list[JsonRecord] = [dict(r) for r in (already_done_receipts or [])]
    split_receipts: list[JsonRecord] = [dict(s) for s in (already_done_splits or [])]
    not_split: list[JsonRecord] = [dict(n) for n in (already_done_not_split or [])]
    take_receipts: list[JsonRecord] = [dict(t) for t in (already_done_takes or [])]
    not_taken: list[dict[str, str]] = [dict(n) for n in (already_done_not_taken or [])]
    created_works: dict[str, JsonRecord] = {
        str(k): dict(v) for k, v in (already_done_created_works or {}).items() if isinstance(v, dict)
    }
    take_keys: dict[str, str] = {str(k): str(v) for k, v in (already_done_take_keys or {}).items() if v}

    arch_by_album = {str(r.get("albumId")): r for r in archive_receipts if r.get("albumId")}
    done_split_ids = {str(s.get("assetId")) for s in split_receipts if s.get("assetId")}
    recorded_not_split_ids = {str(n.get("assetId")) for n in not_split if n.get("assetId")}
    done_take_albums = {str(t.get("albumId")) for t in take_receipts if t.get("albumId")}
    not_taken_ids = {str(n.get("albumId")) for n in not_taken if n.get("albumId")}
    attempted_take_albums: set[str] = set()

    def _emit() -> None:
        if callable(on_progress):
            on_progress(
                list(archive_receipts),
                list(split_receipts),
                list(not_split),
                list(take_receipts),
                list(not_taken),
                {k: dict(v) for k, v in created_works.items()},
                dict(take_keys),
            )

    # Phase 1: Finish any already-archived album whose next step isn't "done" (even if read_desk no longer lists it).
    for entry in list(archive_receipts):
        album_id = str(entry.get("albumId") or "")
        if not album_id:
            continue
        if not _entry_needs_processing(
            entry,
            done_split_ids,
            recorded_not_split_ids,
            done_take_albums,
            take_keys,
            not_taken_ids,
            include_not_taken=True,
        ):
            continue
        batch_key = str(entry.get("batchKey") or f"{key or 'desk'}-{album_id}")
        _run_entry_split_phase(
            app,
            entry,
            plan_id=plan_id,
            batch_key=batch_key,
            ask_id=ask_id,
            usage_map=usage_map,
            split_receipts=split_receipts,
            not_split=not_split,
            done_split_ids=done_split_ids,
            recorded_not_split_ids=recorded_not_split_ids,
            done_take_albums=done_take_albums,
            on_progress=_emit,
        )
        if album_id not in done_take_albums and album_id not in attempted_take_albums:
            attempted_take_albums.add(album_id)
            _take_album_into_work(
                app,
                entry,
                split_receipts,
                created_works,
                take_keys,
                take_receipts,
                not_taken,
                base_key=key or "desk",
                ask_id=ask_id,
                on_progress=_emit,
                on_work_resolved=on_work_resolved,
            )
            if any(str(t.get("albumId") or "") == album_id for t in take_receipts):
                done_take_albums.add(album_id)

    # Phase 2: Check space once up front, then process remaining checked albums listed on the desk.
    pending_albums: list[tuple[JsonRecord, str, list[str]]] = []
    skipped: list[JsonRecord] = []
    for album in desk["albums"]:
        if not album.get("checked"):
            continue
        album_id = str(album["id"])
        if album_id in arch_by_album:
            continue
        members = [
            aid for aid in (album.get("memberIds") or [])
            if not (desk["cutMode"] == "skip" and aid in cut_ids)
        ]
        if not members:
            continue
        missing = [label for key, label in (("missingPlace", "还差地点"), ("missingEvent", "还差事件"))
                   if album.get(key)]
        if missing:
            skipped.append({"albumId": album_id, "missing": missing})
            continue
        pending_albums.append((album, album_id, members))

    desk["skippedAlbums"] = skipped
    if skipped and not pending_albums and not archive_receipts:
        reasons = dict.fromkeys(label for row in skipped for label in row["missing"])
        raise DeskError(422, "missing_name_fields", "、".join(reasons) + "，请补齐后再入库。")

    target_location_id: str | None = None
    if pending_albums:
        scan_rows_by_id: dict[str, JsonRecord] = {}
        if scan_id:
            try:
                scan_doc = load_scan(scan_id)
            except Exception as exc:
                raise DeskError(503, "scan_unreadable", "扫描结果读不到，没有入库任何文件。") from exc
            if not isinstance(scan_doc, dict):
                raise DeskError(503, "scan_unreadable", "扫描结果读不到，没有入库任何文件。")
            for row in scan_doc.get("items") or ():
                if isinstance(row, dict):
                    aid = _item_asset_id(row)
                    if aid:
                        scan_rows_by_id[aid] = row
        archive_root_base = Path(getattr(app, "media_root", None) or local_media_root())
        archive_probe_dir = archive_root_base / archive_batch.ARCHIVE_ROOT_DIRNAME
        if not archive_probe_dir.exists():
            archive_probe_dir = archive_root_base
        total_needed = 0
        local_needed = 0
        any_cloneable = False
        for _album, _album_id, members in pending_albums:
            for aid in members:
                row = scan_rows_by_id.get(aid) or {}
                fbytes = _item_bytes(row)
                total_needed += fbytes
                raw_src = row.get("absolute_path") or row.get("source_path") or row.get("sourcePath") or row.get("path")
                if raw_src and clone_copy.can_same_device_clone(Path(str(raw_src)), archive_probe_dir):
                    any_cloneable = True
                else:
                    local_needed += fbytes
        if any_cloneable:
            local_needed += clone_copy.CLONE_MIN_FREE_BYTES
        try:
            target = archive_replica.pick_archive_target(app, total_needed, local_needed_bytes=local_needed)
        except archive_replica.ReplicaError as exc:
            raise DeskError(exc.status, exc.code, exc.message) from exc
        if int(target.get("shortBytes") or 0) > 0:
            short_txt = _safe_bytes_text(int(target["shortBytes"]))
            raise DeskError(507, "no_space", f"这台电脑和外接盘都放不下了，还差 {short_txt}，来源文件一个没动。")
        target_location_id = target.get("locationId")

    for album, album_id, members in pending_albums:
        batch_key = f"{key or 'desk'}-{album_id}"
        try:
            res = archive_batch.archive_batch(
                plan_id=plan_id,
                batch_revision=plan_rev,
                members=members,
                app=app,
                location_id=target_location_id,
                key=batch_key,
                ask_id=ask_id,
                rename=(mode != "keep"),
                place=album.get("place") or None,
                note=album.get("memo") or None,
                kept_ids=kept_ids,
                lock_wait_seconds=10.0,
            )
        except archive_batch.ArchiveBatchError as exc:
            raise DeskError(exc.status, exc.code, exc.message) from exc

        verified_list = res.get("verified")
        actual_count = len(verified_list) if isinstance(verified_list, list) else len(members)
        long_snaps = _snapshot_long_videos(album)
        to_work_snap = dict(album["toWork"]) if isinstance(album.get("toWork"), dict) else None
        needs_split = any(_long_video_needs_split(lv) for lv in long_snaps)
        initial_next = "split" if needs_split else ("take" if to_work_snap else "done")
        entry = {
            "albumId": album_id,
            "planId": plan_id,
            "batchKey": batch_key,
            "title": str(album.get("place") or album.get("title") or album_id),
            "receiptId": res["receiptId"],
            "batchId": res["batchId"],
            "archivedCount": actual_count,
            "toWork": to_work_snap,
            "longVideos": long_snaps,
            "next": initial_next,
        }
        archive_receipts.append(entry)
        arch_by_album[album_id] = entry
        _emit()

        _run_entry_split_phase(
            app,
            entry,
            plan_id=plan_id,
            batch_key=batch_key,
            ask_id=ask_id,
            usage_map=usage_map,
            split_receipts=split_receipts,
            not_split=not_split,
            done_split_ids=done_split_ids,
            recorded_not_split_ids=recorded_not_split_ids,
            done_take_albums=done_take_albums,
            on_progress=_emit,
        )

        if album_id not in done_take_albums and album_id not in attempted_take_albums:
            attempted_take_albums.add(album_id)
            _take_album_into_work(
                app,
                entry,
                split_receipts,
                created_works,
                take_keys,
                take_receipts,
                not_taken,
                base_key=key or "desk",
                ask_id=ask_id,
                on_progress=_emit,
                on_work_resolved=on_work_resolved,
            )
            if any(str(t.get("albumId") or "") == album_id for t in take_receipts):
                done_take_albums.add(album_id)

    return archive_receipts, split_receipts, not_split, take_receipts, not_taken, created_works, take_keys


def _find_archived_copy_path(app: StudioApplication, receipt_id: str, asset_id: str) -> Path | None:
    try:
        rcpt = archive_batch._load_immutable_receipt(archive_batch._receipt_path(app, receipt_id))
    except archive_batch.ArchiveBatchError as exc:
        raise DeskError(exc.status, exc.code, exc.message) from exc
    except (OSError, ValueError, TypeError) as exc:
        raise DeskError(503, "receipt_unreadable", "归档回执读不到，没法确认长视频副本。") from exc
    base = rcpt.get("archive_base") or rcpt.get("target_root")
    if not base:
        return None
    safe_id = archive_batch._safe_asset_id(asset_id)
    for item in rcpt.get("copied_files") or []:
        if item.get("asset_id") in (asset_id, safe_id) and item.get("relative_path"):
            return Path(base) / item["relative_path"]
    return None


def _run_cut_tiers(
    app: StudioApplication,
    scan: JsonRecord,
    desk: JsonRecord,
    usage_map: dict[str, list[str]],
    *,
    key: str,
    ask_id: str | None = None,
) -> JsonRecord:
    cut_items = desk["cutItems"]
    if not cut_items:
        return {"receiptId": None, "trashedCount": 0, "freedBytes": 0, "cutMode": desk["cutMode"]}
    row_by_id = {_item_asset_id(r): r for r in scan["items"] if isinstance(r, dict)}
    decisions = []
    tier_items = []
    added_item_ids: set[str] = set()
    for item in cut_items:
        aid = item["assetId"]
        row = row_by_id.get(aid) or {}
        dec: JsonRecord = {
            "assetId": aid,
            "tier": footage_tiers.TIER_CUT,
            "action": "cut",
            "reasonCode": item.get("reasonCode") or "",
        }
        if item.get("keepAssetId"):
            dec["keepAssetId"] = item["keepAssetId"]
        if item.get("keepSha256"):
            dec["keepSha256"] = item["keepSha256"]
        decisions.append(dec)
        entry: JsonRecord = {
            "assetId": aid,
            "sha256": _item_sha(row),
            "bytes": int(item.get("bytes") or 0),
        }
        abs_p = row.get("absolute_path") or row.get("path")
        if desk["cutMode"] == "trash" and isinstance(abs_p, str) and abs_p:
            entry["path"] = abs_p
        tier_items.append(entry)
        added_item_ids.add(aid)
        # Include keeper metadata (with live path) so Boundary 3 can verify it on disk.
        keep_aid = str(item.get("keepAssetId") or "")
        if keep_aid and keep_aid not in added_item_ids and keep_aid in row_by_id:
            k_row = row_by_id[keep_aid]
            k_entry: JsonRecord = {
                "assetId": keep_aid,
                "sha256": _item_sha(k_row),
                "bytes": _item_bytes(k_row),
            }
            k_abs = k_row.get("absolute_path") or k_row.get("path")
            if isinstance(k_abs, str) and k_abs:
                k_entry["path"] = k_abs
            tier_items.append(k_entry)
            added_item_ids.add(keep_aid)
    try:
        res = footage_tiers.apply_tiers(
            desk["planId"],
            decisions,
            key=key,
            ask_id=ask_id,
            items=tier_items,
            cut_mode=desk["cutMode"],
            media_root=local_media_root(),
            in_use_checker=lambda aid: aid in usage_map,
            app=app,
        )
    except footage_tiers.FootageTiersError as exc:
        raise DeskError(exc.status, exc.code, exc.message) from exc
    return {
        "receiptId": res.get("receiptId"),
        "trashedCount": len(cut_items),
        "freedBytes": sum(int(i.get("bytes") or 0) for i in cut_items),
        "cutMode": desk["cutMode"],
    }


def _register_questions(state: JsonRecord, questions: list[JsonRecord]) -> None:
    reg = dict(state.get("questionRegistry") or {})
    max_no = int(state.get("nextQuestionNo") or 1) - 1
    for q in questions:
        qid = str(q["id"])
        no = int(q["no"])
        max_no = max(max_no, no)
        short_label = str(q.get("shortName") or "")
        for prefix in (f"{_circled_no(no)} ", f"{no} "):
            if short_label.startswith(prefix):
                short_label = short_label[len(prefix):]
                break
        reg[qid] = {
            "id": qid,
            "no": no,
            "kind": q["kind"],
            "assetIds": list(q["assetIds"]),
            "ask": q.get("ask"),
            "why": q.get("why"),
            "shortLabel": short_label,
            "options": list(q.get("options") or []),
            "defaultOption": q.get("defaultOption"),
            "meta": dict(q.get("meta") or {}),
        }
    state["questionRegistry"] = reg
    state["nextQuestionNo"] = max(int(state.get("nextQuestionNo") or 1), max_no + 1)


def _naming_unit_key(row: JsonRecord) -> str:
    group = str(row.get("group_id") or _item_asset_id(row))
    if group.startswith("recording:"):
        group += ":" + str(row.get("part"))
    return group


def _group_member_units(member_ids: list[str], scan_rows: list[JsonRecord]) -> list[JsonRecord]:
    """Group album memberIds into naming units in order, matching rename_media_file._units."""
    row_by_id = {_item_asset_id(r): r for r in scan_rows if isinstance(r, dict)}
    units: list[JsonRecord] = []
    by_key: dict[str, JsonRecord] = {}
    for aid in member_ids:
        row = row_by_id.get(aid)
        ukey = _naming_unit_key(row) if row is not None else aid
        unit = by_key.get(ukey)
        if unit is None:
            unit = {"key": ukey, "memberIds": [], "rows": []}
            by_key[ukey] = unit
            units.append(unit)
        unit["memberIds"].append(aid)
        if row is not None:
            unit["rows"].append(row)
    for unit in units:
        if unit["rows"]:
            owner_row = min(
                unit["rows"],
                key=lambda r: (r.get("media_type") == "metadata", r.get("live_photo_role") != "still"),
            )
            unit["owner"] = _item_asset_id(owner_row)
        else:
            unit["owner"] = unit["memberIds"][0]
    return units


def _plan_album_seq(
    member_ids: list[str],
    scan_rows: list[JsonRecord],
    seq_start: int | None,
) -> tuple[list[str], dict[str, int | None]]:
    """Compute (unit_owners, {assetId: seq_or_None}) per naming unit.

    Shared by _album_op, _preview_op, and _apply_told_fields undo snapshots so
    Live Photo pairs and RAW+JPG pairs consume one sequence number and never skip.
    """
    units = _group_member_units(member_ids, scan_rows)
    owners = [str(u["owner"]) for u in units]
    if seq_start is None:
        return owners, {aid: None for u in units for aid in u["memberIds"]}
    if seq_start + max(0, len(units) - 1) > 999:
        raise DeskError(422, "invalid_naming", "整组序号超出 999 上限。")
    seq_by_id: dict[str, int | None] = {}
    for idx_u, unit in enumerate(units):
        seq_val = seq_start + idx_u
        for aid in unit["memberIds"]:
            seq_by_id[aid] = seq_val
    return owners, seq_by_id


def _snapshot_manual_fields(name_plan: JsonRecord | None, asset_ids: list[str], fields: tuple[str, ...]) -> dict[str, JsonRecord]:
    manual = (name_plan or {}).get("manual") or {}
    snap: dict[str, JsonRecord] = {}
    for aid in asset_ids:
        entry = manual.get(aid) if isinstance(manual.get(aid), dict) else {}
        snap[aid] = {f: entry.get(f) for f in fields}
    return snap


def _build_question_manual_edits(
    q: JsonRecord,
    ans_value: JsonValue,
    scan_rows: list[JsonRecord],
    name_lookup: dict[str, JsonRecord],
    prior_manual: dict[str, JsonRecord] | None = None,
) -> list[JsonRecord]:
    text = str(ans_value or "").strip()
    kind = q["kind"]
    edits: list[JsonRecord] = []
    if text in _SKIP_ANSWER_VALUES:
        # "先不写" / "不写日期": restore prior fields if previously written by answering this question.
        if prior_manual:
            for aid, fields in prior_manual.items():
                edits.append({"assetId": aid, **fields})
        return edits
    if kind == "name":
        for aid in q["assetIds"]:
            edits.append({"assetId": aid, "picture": text, "confirmed": True})
    elif kind == "day":
        for aid in q["assetIds"]:
            edits.append({"assetId": aid, "place": text})
    elif kind == "date":
        ymd = _normalize_answer_date(text, scan_rows, name_lookup)
        if ymd:
            for aid in q["assetIds"]:
                edits.append({"assetId": aid, "date": ymd})
    return edits


def _answer_op(app: StudioApplication, value: JsonRecord) -> JsonRecord:
    scan_id, scan, plan_id, name_plan = _resolve_scan_and_plan(app, scan_id=value.get("scanId"), plan_id=value.get("planId"))
    desk = read_desk(app, scan_id=scan_id, plan_id=plan_id)
    scan_rows = [r for r in scan["items"] if isinstance(r, dict) and r.get("media_type") != "metadata"]
    name_lookup = _build_name_lookup(name_plan)
    state_path, state = _load_desk_state(plan_id, scan_id)
    with _locked(state_path):
        state_path, state = _load_desk_state(plan_id, scan_id)
        _check_revision(state, value.get("expectedRevision"))
        action = value["action"]
        answers = dict(state.get("answers") or {})
        answer_undo = dict(state.get("answerUndo") or {})
        _register_questions(state, desk["questions"])
        q_by_id = {str(q["id"]): q for q in desk["questions"]}
        q_by_no = {str(q["no"]): q for q in desk["questions"]}
        manual_edits: list[JsonRecord] = []
        fresh_plan = _load_plan_fresh(plan_id)

        if action == "set":
            for raw_key, ans in (value.get("answers") or {}).items():
                key_str = str(raw_key)
                q = q_by_id.get(key_str) or (q_by_no.get(key_str) if key_str in q_by_no else None)
                if q is None:
                    raise DeskError(422, "invalid_question", f"找不到这一题（{key_str}）。")
                qid = str(q["id"])
                kind_fields = ("picture", "confirmed") if q["kind"] == "name" else ("place",) if q["kind"] == "day" else ("date",)
                if qid not in answer_undo:
                    answer_undo[qid] = _snapshot_manual_fields(fresh_plan, q["assetIds"], kind_fields)
                answers[qid] = {"value": ans, "by": "human"}
                manual_edits.extend(
                    _build_question_manual_edits(q, ans, scan_rows, name_lookup, answer_undo.get(qid))
                )
        elif action == "fill_rest":
            for q in desk["questions"]:
                qid = str(q["id"])
                if qid not in answers:
                    default_opt = q["defaultOption"]
                    kind_fields = ("picture", "confirmed") if q["kind"] == "name" else ("place",) if q["kind"] == "day" else ("date",)
                    if qid not in answer_undo:
                        answer_undo[qid] = _snapshot_manual_fields(fresh_plan, q["assetIds"], kind_fields)
                    answers[qid] = {"value": default_opt, "by": "ai"}
                    manual_edits.extend(
                        _build_question_manual_edits(q, default_opt, scan_rows, name_lookup, answer_undo.get(qid))
                    )
        elif action == "complete":
            state["askComplete"] = True
            state.setdefault("lanes", {})["ask"] = "done"
        elif action == "reopen":
            state["askComplete"] = False
            state.setdefault("lanes", {})["ask"] = "todo"
        state["answers"] = answers
        state["answerUndo"] = answer_undo
        if manual_edits:
            _sync_name_plan_manual(plan_id, scan_id, manual_edits)
        _bump_and_save(state_path, state)
    return read_desk(app, scan_id=scan_id, plan_id=plan_id)


def _album_op(app: StudioApplication, value: JsonRecord) -> JsonRecord:
    scan_id, scan, plan_id, name_plan = _resolve_scan_and_plan(app, scan_id=value.get("scanId"), plan_id=value.get("planId"))
    desk = read_desk(app, scan_id=scan_id, plan_id=plan_id)
    scan_rows = [r for r in scan["items"] if isinstance(r, dict) and r.get("media_type") != "metadata"]
    name_lookup = _build_name_lookup(name_plan)
    target_album = next((a for a in desk["albums"] if a["id"] == value["albumId"]), None)
    state_path, state = _load_desk_state(plan_id, scan_id)
    with _locked(state_path):
        state_path, state = _load_desk_state(plan_id, scan_id)
        _check_revision(state, value.get("expectedRevision"))
        album_id = value["albumId"]
        overrides = dict(state.get("albumOverrides") or {})
        ov = dict(overrides.get(album_id) or {})
        album_reg = dict(state.get("albumRegistry") or {})
        album_undo = dict(state.get("albumUndo") or {})
        fresh_plan = _load_plan_fresh(plan_id)
        manual_edits: list[JsonRecord] = []

        if target_album is not None:
            album_reg[album_id] = {
                "memberIds": list(target_album["memberIds"]),
                "originKey": [target_album["date"], target_album["place"]],
            }

        for field in ("checked", "place", "event", "memo", "longMode"):
            if field in value:
                ov[field] = value[field]
        if "toWork" in value:
            raw_to = value["toWork"]
            if raw_to is None:
                ov["toWork"] = None
            elif isinstance(raw_to, dict):
                if "id" in raw_to and raw_to["id"]:
                    wanted_id = str(raw_to["id"])
                    if wanted_id.startswith("new:"):
                        pending_match = None
                        for other_ov in overrides.values():
                            if isinstance(other_ov, dict) and isinstance(other_ov.get("toWork"), dict):
                                tw = other_ov["toWork"]
                                if str(tw.get("id") or "") == wanted_id:
                                    pending_match = {"id": wanted_id, "title": str(tw.get("title") or wanted_id), "isNew": True}
                                    break
                        if pending_match is None and raw_to.get("title"):
                            pending_match = {"id": wanted_id, "title": str(raw_to["title"]).strip(), "isNew": True}
                        if pending_match is None:
                            raise DeskError(404, "project_not_found", "找不到指定的作品。")
                        ov["toWork"] = pending_match
                    else:
                        opts, opts_err = _work_options_with_error(app)
                        if opts_err:
                            raise DeskError(503, "works_unreadable", opts_err)
                        matched = next((o for o in opts if o["id"] == wanted_id), None)
                        if matched is None:
                            raise DeskError(404, "project_not_found", "找不到指定的作品。")
                        ov["toWork"] = dict(matched)
                elif "newTitle" in raw_to and str(raw_to["newTitle"]).strip():
                    new_title = str(raw_to["newTitle"]).strip()
                    ov["toWork"] = {
                        "id": _pending_new_work_id(new_title),
                        "title": new_title,
                        "isNew": True,
                    }
                else:
                    ov["toWork"] = None
            elif isinstance(raw_to, str):
                text = raw_to.strip()
                if not text or "只入库" in text or "不放进" in text:
                    ov["toWork"] = None
                else:
                    opts, opts_err = _work_options_with_error(app)
                    if opts_err:
                        raise DeskError(503, "works_unreadable", opts_err)
                    matched = next((o for o in opts if o["id"] == text or o["title"] == text), None)
                    ov["toWork"] = dict(matched) if matched is not None else {"id": text, "title": text}

        if target_album is not None:
            from intake import desk_naming

            for field in ("place", "event"):
                if not isinstance(value.get(field), str):
                    continue
                raw_txt = value[field].strip()
                if raw_txt:
                    ok, cleaned = desk_naming.validate_field(field, raw_txt)
                    if not ok:
                        raise DeskError(422, "invalid_naming", str(cleaned))
                    ov[field] = cleaned
                else:
                    ov[field] = ""
                undo_key = f"{album_id}:{field}"
                if undo_key not in album_undo:
                    album_undo[undo_key] = _snapshot_manual_fields(fresh_plan, target_album["memberIds"], (field,))
                for aid in target_album["memberIds"]:
                    manual_edits.append({"assetId": aid, field: ov[field]})

            if "date" in value:
                raw_d = value["date"]
                if raw_d is None or (isinstance(raw_d, str) and not raw_d.strip()):
                    ov.pop("date", None)
                    undo_key = f"{album_id}:date"
                    if undo_key not in album_undo:
                        album_undo[undo_key] = _snapshot_manual_fields(fresh_plan, target_album["memberIds"], ("date",))
                    for aid in target_album["memberIds"]:
                        manual_edits.append({"assetId": aid, "date": None})
                else:
                    iso_in = _format_iso_date(str(raw_d)) if isinstance(raw_d, str) and re.fullmatch(r"\d{8}", raw_d.strip()) else raw_d
                    ok, norm_d = desk_naming.validate_field("date", iso_in)
                    if not ok or not norm_d:
                        raise DeskError(422, "invalid_naming", str(norm_d))
                    ymd = norm_d.replace("-", "")
                    ov["date"] = ymd
                    undo_key = f"{album_id}:date"
                    if undo_key not in album_undo:
                        album_undo[undo_key] = _snapshot_manual_fields(fresh_plan, target_album["memberIds"], ("date",))
                    for aid in target_album["memberIds"]:
                        manual_edits.append({"assetId": aid, "date": ymd})

            if "time" in value:
                raw_t = value["time"]
                if raw_t is None or (isinstance(raw_t, str) and not raw_t.strip()):
                    ov.pop("time", None)
                    undo_key = f"{album_id}:time"
                    if undo_key not in album_undo:
                        album_undo[undo_key] = _snapshot_manual_fields(fresh_plan, target_album["memberIds"], ("time",))
                    for aid in target_album["memberIds"]:
                        manual_edits.append({"assetId": aid, "time": None})
                else:
                    ok, norm_t = desk_naming.validate_field("time", raw_t)
                    if not ok or not norm_t:
                        raise DeskError(422, "invalid_naming", str(norm_t))
                    ov["time"] = norm_t
                    undo_key = f"{album_id}:time"
                    if undo_key not in album_undo:
                        album_undo[undo_key] = _snapshot_manual_fields(fresh_plan, target_album["memberIds"], ("time",))
                    for aid in target_album["memberIds"]:
                        manual_edits.append({"assetId": aid, "time": norm_t})

            if "seqStart" in value or "seq" in value:
                raw_s = value["seqStart"] if "seqStart" in value else value["seq"]
                member_ids = target_album["memberIds"]
                if raw_s is None or (isinstance(raw_s, str) and not raw_s.strip()):
                    ov.pop("seqStart", None)
                    owners, seq_map = _plan_album_seq(member_ids, scan_rows, None)
                    undo_key = f"{album_id}:seq"
                    if undo_key not in album_undo:
                        album_undo[undo_key] = _snapshot_manual_fields(fresh_plan, owners, ("seq",))
                    for aid, seq_val in seq_map.items():
                        manual_edits.append({"assetId": aid, "seq": seq_val})
                else:
                    ok, norm_s = desk_naming.validate_field("seq", raw_s)
                    if not ok or not isinstance(norm_s, int):
                        raise DeskError(422, "invalid_naming", str(norm_s))
                    owners, seq_map = _plan_album_seq(member_ids, scan_rows, norm_s)
                    ov["seqStart"] = norm_s
                    undo_key = f"{album_id}:seq"
                    if undo_key not in album_undo:
                        album_undo[undo_key] = _snapshot_manual_fields(fresh_plan, owners, ("seq",))
                    for aid, seq_val in seq_map.items():
                        manual_edits.append({"assetId": aid, "seq": seq_val})

        if isinstance(value.get("longVideo"), dict):
            lv = value["longVideo"]
            lv_aid = str(lv.get("assetId") or "")
            lv_mode = str(lv.get("mode") or "")
            if lv_aid and lv_mode in ("cut", "whole"):
                long_modes = dict(ov.get("longModes") or {})
                long_modes[lv_aid] = lv_mode
                ov["longModes"] = long_modes

        if isinstance(value.get("itemEdit"), dict):
            from intake import desk_naming

            edit = dict(value["itemEdit"])
            aid = str(edit.pop("assetId", ""))
            if aid:
                item_edits = dict(ov.get("itemEdits") or {})
                cur = dict(item_edits.get(aid) or {})
                plan_edit: JsonRecord = {"assetId": aid}
                undo_fields: list[str] = []
                if "what" in edit and isinstance(edit["what"], str):
                    raw_w = edit["what"].strip()
                    if raw_w:
                        ok, cleaned_w = desk_naming.validate_field("picture", raw_w)
                        if not ok:
                            raise DeskError(422, "invalid_naming", str(cleaned_w))
                        raw_w = cleaned_w
                    cur["what"] = raw_w
                    plan_edit["picture"] = raw_w
                    plan_edit["confirmed"] = True
                    undo_fields.extend(["picture", "confirmed"])
                elif "title" in edit and isinstance(edit["title"], str):
                    raw_t = edit["title"].strip()
                    cur["title"] = raw_t
                    plan_edit["picture"] = raw_t
                    plan_edit["confirmed"] = True
                    undo_fields.extend(["picture", "confirmed"])
                for field in ("place", "event"):
                    if isinstance(edit.get(field), str):
                        raw_f = edit[field].strip()
                        if raw_f:
                            ok, cleaned_f = desk_naming.validate_field(field, raw_f)
                            if not ok:
                                raise DeskError(422, "invalid_naming", str(cleaned_f))
                            raw_f = cleaned_f
                        cur[field] = raw_f
                        plan_edit[field] = raw_f
                        undo_fields.append(field)
                if "scene" in edit and isinstance(edit["scene"], str):
                    cur["scene"] = edit["scene"].strip()
                    plan_edit["scene"] = edit["scene"].strip()
                    undo_fields.append("scene")
                if "tags" in edit and isinstance(edit["tags"], list):
                    cur["tags"] = list(edit["tags"])
                    plan_edit["tags"] = list(edit["tags"])
                    undo_fields.append("tags")
                if "date" in edit:
                    raw_d = edit["date"]
                    if raw_d is None or (isinstance(raw_d, str) and not raw_d.strip()):
                        cur.pop("date", None)
                        plan_edit["date"] = None
                        undo_fields.append("date")
                    elif isinstance(raw_d, str):
                        iso_in = _format_iso_date(raw_d) if re.fullmatch(r"\d{8}", raw_d.strip()) else raw_d.strip()
                        ok, norm_d = desk_naming.validate_field("date", iso_in)
                        if ok and norm_d:
                            ymd = norm_d.replace("-", "")
                        else:
                            ymd = _normalize_answer_date(raw_d, scan_rows, name_lookup)
                            if not ymd:
                                raise DeskError(422, "invalid_naming", str(norm_d))
                        cur["date"] = _format_iso_date(ymd)
                        plan_edit["date"] = ymd
                        undo_fields.append("date")
                    else:
                        raise DeskError(422, "invalid_naming", "拍摄日期格式不对")
                if "time" in edit:
                    raw_tm = edit["time"]
                    if raw_tm is None or (isinstance(raw_tm, str) and not raw_tm.strip()):
                        cur.pop("time", None)
                        plan_edit["time"] = None
                        undo_fields.append("time")
                    else:
                        ok, norm_tm = desk_naming.validate_field("time", raw_tm)
                        if not ok or not norm_tm:
                            raise DeskError(422, "invalid_naming", str(norm_tm))
                        cur["time"] = norm_tm
                        plan_edit["time"] = norm_tm
                        undo_fields.append("time")
                if "seq" in edit:
                    raw_sq = edit["seq"]
                    if raw_sq is None or (isinstance(raw_sq, str) and not raw_sq.strip()):
                        cur.pop("seq", None)
                        plan_edit["seq"] = None
                        undo_fields.append("seq")
                    else:
                        ok, norm_sq = desk_naming.validate_field("seq", raw_sq)
                        if not ok or not isinstance(norm_sq, int):
                            raise DeskError(422, "invalid_naming", str(norm_sq))
                        cur["seq"] = norm_sq
                        plan_edit["seq"] = norm_sq
                        undo_fields.append("seq")
                for extra_k, extra_v in edit.items():
                    if extra_k not in ("what", "title", "place", "event", "scene", "tags", "date", "time", "seq"):
                        cur[extra_k] = extra_v
                if cur:
                    item_edits[aid] = cur
                else:
                    item_edits.pop(aid, None)
                ov["itemEdits"] = item_edits
                if undo_fields:
                    undo_key = f"{album_id}:item:{aid}"
                    existing_snap = dict(album_undo.get(undo_key) or {})
                    cur_snap = _snapshot_manual_fields(fresh_plan, [aid], tuple(undo_fields)).get(aid, {})
                    merged_aid = dict(existing_snap.get(aid) or {})
                    for f, v in cur_snap.items():
                        merged_aid.setdefault(f, v)
                    existing_snap[aid] = merged_aid
                    album_undo[undo_key] = existing_snap
                if len(plan_edit) > 1:
                    manual_edits.append(plan_edit)

        overrides[album_id] = ov
        state["albumOverrides"] = overrides
        state["albumRegistry"] = album_reg
        state["albumUndo"] = album_undo
        if manual_edits:
            _sync_name_plan_manual(plan_id, scan_id, manual_edits)
        _bump_and_save(state_path, state)
    return read_desk(app, scan_id=scan_id, plan_id=plan_id)


def _keep_op(app: StudioApplication, value: JsonRecord) -> JsonRecord:
    scan_id, _, plan_id, _ = _resolve_scan_and_plan(app, scan_id=value.get("scanId"), plan_id=value.get("planId"))
    state_path, state = _load_desk_state(plan_id, scan_id)
    with _locked(state_path):
        state_path, state = _load_desk_state(plan_id, scan_id)
        _check_revision(state, value.get("expectedRevision"))
        kept = {str(x) for x in (state.get("keptIds") or [])}
        aid = value["assetId"]
        is_kept = bool(value["kept"])
        if is_kept:
            kept.add(aid)
        else:
            kept.discard(aid)
        state["keptIds"] = sorted(kept)
        _sync_name_plan_manual(
            plan_id,
            scan_id,
            [{"assetId": aid, "tier": "可能有用" if is_kept else None}],
        )
        _bump_and_save(state_path, state)
    return read_desk(app, scan_id=scan_id, plan_id=plan_id)


def _sync_name_plan_manual(
    plan_id: str,
    scan_id: str,
    edits: list[JsonRecord],
) -> JsonRecord | None:
    """Apply manual edits to an existing F02 name plan; values of None remove keys."""
    if not edits:
        return None
    from media_ops.rename_media_file import draft_names, load_name_plan

    plan = _load_plan_fresh(plan_id)
    if plan is None:
        return None
    cleaned: list[JsonRecord] = []
    for edit in edits:
        aid = str(edit.get("assetId") or "")
        if not aid:
            continue
        row: JsonRecord = {"assetId": aid}
        for k, v in edit.items():
            if k == "assetId":
                continue
            row[k] = v
        if len(row) > 1:
            cleaned.append(row)
    if not cleaned:
        return plan

    batch_id = plan.get("batchId")
    try:
        return draft_names(
            scan_id,
            batchId=batch_id,
            manual=cleaned,
        )
    except DeskError:
        return load_name_plan(plan_id)


def _preflight_undo_commits(app: StudioApplication, targets: list[JsonRecord]) -> None:
    """Read-only preflight: if any take receipt or partial take key is in use, abort before touching any file."""
    for target in targets:
        if not isinstance(target, dict):
            continue
        for _, take_key in reversed(list((target.get("takeKeys") or {}).items())):
            if take_key:
                try:
                    take_assets._check_take_undo_allowed(app, key=str(take_key))
                except take_assets.TakeAssetsError as exc:
                    raise DeskError(exc.status, exc.code, exc.message) from exc
        for tr in reversed(list(target.get("takeReceipts") or [])):
            if isinstance(tr, dict) and tr.get("receiptId"):
                try:
                    take_assets._check_take_undo_allowed(app, receipt_id=str(tr["receiptId"]))
                except take_assets.TakeAssetsError as exc:
                    raise DeskError(exc.status, exc.code, exc.message) from exc


def _merge_commit_round_records(
    primary: JsonRecord,
    secondary: JsonRecord | None,
) -> JsonRecord:
    """Merge journal.steps.archive and state.commits entry by receiptId (plus takeKeys & createdWorks)."""
    if not isinstance(secondary, dict):
        return {
            "archiveReceipts": [dict(r) for r in (primary.get("archiveReceipts") or []) if isinstance(r, dict)],
            "splitReceipts": [dict(s) for s in (primary.get("splitReceipts") or []) if isinstance(s, dict)],
            "takeReceipts": [dict(t) for t in (primary.get("takeReceipts") or []) if isinstance(t, dict)],
            "takeKeys": {str(k): str(v) for k, v in (primary.get("takeKeys") or {}).items() if v},
            "createdWorks": {str(k): dict(v) for k, v in (primary.get("createdWorks") or {}).items() if isinstance(v, dict)},
            "notSplit": [dict(n) for n in (primary.get("notSplit") or []) if isinstance(n, dict)],
            "notTaken": [dict(n) for n in (primary.get("notTaken") or []) if isinstance(n, dict)],
        }

    def _merge_by_receipt_id(list_a: list[JsonRecord], list_b: list[JsonRecord]) -> list[JsonRecord]:
        out: list[JsonRecord] = []
        seen: dict[str, int] = {}
        for src in (list_a or [], list_b or []):
            for item in src:
                if not isinstance(item, dict):
                    continue
                rid = str(item.get("receiptId") or "")
                if rid and rid in seen:
                    # Prefer the richer record if secondary carries newer metadata (e.g. longVideos/next).
                    merged_item = dict(out[seen[rid]])
                    for k, v in item.items():
                        if v is not None and (k not in merged_item or merged_item[k] is None):
                            merged_item[k] = v
                    out[seen[rid]] = merged_item
                else:
                    if rid:
                        seen[rid] = len(out)
                    out.append(dict(item))
        return out

    merged_take_keys: dict[str, str] = {}
    seen_tk_vals: set[str] = set()
    for src in (primary, secondary):
        for k, v in (src.get("takeKeys") or {}).items():
            if not v or str(v) in seen_tk_vals:
                continue
            seen_tk_vals.add(str(v))
            out_k = str(k)
            if out_k in merged_take_keys:
                i = 2
                while f"{out_k}__extra_{i}" in merged_take_keys:
                    i += 1
                out_k = f"{out_k}__extra_{i}"
            merged_take_keys[out_k] = str(v)

    merged_created_works: dict[str, JsonRecord] = {}
    for src in (primary, secondary):
        for k, v in (src.get("createdWorks") or {}).items():
            if isinstance(v, dict):
                merged_created_works[str(k)] = dict(v)

    return {
        "archiveReceipts": _merge_by_receipt_id(primary.get("archiveReceipts"), secondary.get("archiveReceipts")),
        "splitReceipts": _merge_by_receipt_id(primary.get("splitReceipts"), secondary.get("splitReceipts")),
        "takeReceipts": _merge_by_receipt_id(primary.get("takeReceipts"), secondary.get("takeReceipts")),
        "takeKeys": merged_take_keys,
        "createdWorks": merged_created_works,
        "notSplit": [dict(n) for n in (secondary.get("notSplit") or primary.get("notSplit") or []) if isinstance(n, dict)],
        "notTaken": [dict(n) for n in (secondary.get("notTaken") or primary.get("notTaken") or []) if isinstance(n, dict)],
    }


def _undo_orphan_run_journals(app: StudioApplication, run_id: str) -> None:
    """Undo or cancel archive journals started by run_id before it could record a receipt."""
    prefix = f"{run_id}-archive-"
    try:
        journals_dir = archive_batch._store_root(app) / "journals"
    except archive_batch.ArchiveBatchError:
        return
    if not journals_dir.exists():
        return
    for path in sorted(journals_dir.glob("*.json")):
        if path.is_symlink():
            continue
        batch_id = path.stem
        try:
            peek = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(peek, dict) or not str(peek.get("key") or "").startswith(prefix):
            continue
        if str(peek.get("state") or "") == "undone":
            continue
        try:
            archive_batch.cancel_or_undo_batch(
                batch_id,
                app=app,
                key=f"undo-{run_id}-{batch_id}",
            )
        except archive_batch.ArchiveBatchError as exc:
            raise DeskError(exc.status, exc.code, exc.message) from exc


def _undo_commit_round(
    app: StudioApplication,
    target: JsonRecord,
    *,
    undo_prefix: str,
    on_progress: Callable[..., None] | None = None,
) -> list[dict[str, str]]:
    """Undo one commit round in strict order: cancel partial takes -> undo_take -> createdWorks -> split -> archive."""
    reverted_works: list[dict[str, str]] = []
    removed_work_ids: set[str] = set()
    created_works: JsonRecord = dict(target.get("createdWorks") or {})

    def _record_removed_work(removed_pid: str | None) -> None:
        if not removed_pid:
            return
        removed_work_ids.add(str(removed_pid))
        for pending_id, info in list(created_works.items()):
            if isinstance(info, dict) and str(info.get("id") or "") == str(removed_pid):
                reverted_works.append({
                    "pendingId": str(info.get("pendingId") or pending_id),
                    "id": str(removed_pid),
                    "title": str(info.get("title") or ""),
                })
                created_works.pop(pending_id, None)
        target["createdWorks"] = created_works

    # 1a) Cancel any interrupted/in-progress take keys first.
    rem_take_keys: dict[str, str] = dict(target.get("takeKeys") or {})
    for alb_id, take_key in reversed(list(rem_take_keys.items())):
        if take_key:
            try:
                cres = take_assets.cancel_take(app, str(take_key))
            except take_assets.TakeAssetsError as exc:
                target["takeKeys"] = rem_take_keys
                if callable(on_progress):
                    on_progress()
                raise DeskError(exc.status, exc.code, exc.message) from exc
            _record_removed_work(cres.get("removedWork"))
        rem_take_keys.pop(alb_id, None)
        target["takeKeys"] = rem_take_keys
        if callable(on_progress):
            on_progress()

    # 1b) Undo completed take receipts in reverse order.
    rem_takes = list(target.get("takeReceipts") or [])
    for tr in reversed(list(rem_takes)):
        t_rcpt = tr.get("receiptId") if isinstance(tr, dict) else None
        if t_rcpt:
            try:
                ures = take_assets.undo_take(app, str(t_rcpt))
            except take_assets.TakeAssetsError as exc:
                target["takeReceipts"] = rem_takes
                if callable(on_progress):
                    on_progress()
                raise DeskError(exc.status, exc.code, exc.message) from exc
            _record_removed_work(ures.get("removedWork"))
        rem_takes.pop()
        target["takeReceipts"] = rem_takes
        if callable(on_progress):
            on_progress()

    # 1c) Remove any created work where zero items were ever placed (only if untouched).
    for pending_id, info in list(created_works.items()):
        if not isinstance(info, dict):
            created_works.pop(pending_id, None)
            continue
        real_id = str(info.get("id") or "")
        if real_id and real_id not in removed_work_ids:
            removed_pid = take_assets._remove_created_work_if_untouched(app, real_id)
            if removed_pid:
                _record_removed_work(removed_pid)
        created_works.pop(pending_id, None)
        target["createdWorks"] = created_works
        if callable(on_progress):
            on_progress()

    # 2a) Recover any split receipt that finished on disk right before crash without being recorded yet.
    rem_splits = list(target.get("splitReceipts") or [])
    for ar in list(target.get("archiveReceipts") or []):
        if not isinstance(ar, dict):
            continue
        for lv in ar.get("longVideos") or []:
            if not isinstance(lv, dict) or not lv.get("assetId"):
                continue
            long_aid = str(lv["assetId"])
            if any(isinstance(s, dict) and str(s.get("assetId") or "") == long_aid for s in rem_splits):
                continue
            j_path = split_long_video._journal_path(long_aid, app=app)
            if not j_path.exists() and not j_path.is_symlink():
                continue
            archived_path = None
            try:
                archived_path = _find_archived_copy_path(app, str(ar.get("receiptId") or ""), long_aid)
            except DeskError:
                pass
            batch_key = str(ar.get("batchKey") or "")
            split_key = f"{batch_key}-split-{long_aid}" if batch_key else ""
            try:
                rec = _recover_existing_split_receipt(
                    app,
                    long_aid,
                    plan_id=str(ar.get("planId") or ""),
                    split_key=split_key,
                    archived_path=archived_path,
                )
            except split_long_video.SplitLongVideoError:
                rec = None
            if rec and rec.get("receiptId"):
                rem_splits.append({
                    "albumId": str(ar.get("albumId") or ""),
                    "assetId": long_aid,
                    "receiptId": rec["receiptId"],
                    "parts": len(rec.get("parts") or []),
                })
                target["splitReceipts"] = rem_splits
                if callable(on_progress):
                    on_progress()

    # 2b) Undo splits BEFORE archives so archived originals are restored before verification.
    for s in reversed(list(rem_splits)):
        s_rcpt = s.get("receiptId") if isinstance(s, dict) else None
        if s_rcpt:
            try:
                split_long_video.undo_split(s_rcpt, app=app)
            except split_long_video.SplitLongVideoError as exc:
                target["splitReceipts"] = rem_splits
                if callable(on_progress):
                    on_progress()
                raise DeskError(exc.status, exc.code, exc.message) from exc
        rem_splits.pop()
        target["splitReceipts"] = rem_splits
        if callable(on_progress):
            on_progress()

    # 3) Undo archives in reverse order, popping only receipts that succeeded.
    rem_archives = list(target.get("archiveReceipts") or [])
    for r in reversed(list(rem_archives)):
        r_rcpt = r.get("receiptId") if isinstance(r, dict) else None
        if r_rcpt:
            try:
                archive_batch.undo_archive_batch(
                    r_rcpt,
                    app=app,
                    key=f"undo-{undo_prefix}-{r_rcpt}",
                )
            except archive_batch.ArchiveBatchError as exc:
                target["archiveReceipts"] = rem_archives
                if callable(on_progress):
                    on_progress()
                raise DeskError(exc.status, exc.code, exc.message) from exc
        rem_archives.pop()
        target["archiveReceipts"] = rem_archives
        if callable(on_progress):
            on_progress()

    target["notTaken"] = []
    target["notSplit"] = []
    return reverted_works


def _finish_commit_round_pending(
    app: StudioApplication,
    plan_id: str,
    target: JsonRecord,
    usage_map: dict[str, list[str]],
    *,
    base_key: str,
    ask_id: str | None = None,
    include_not_taken: bool = True,
    on_progress: Callable[..., None] | None = None,
    on_work_resolved: Callable[..., None] | None = None,
) -> None:
    """Finish any pending split or take steps on an existing commit round without re-archiving."""
    arch_list = [dict(r) for r in (target.get("archiveReceipts") or []) if isinstance(r, dict)]
    split_list = [dict(s) for s in (target.get("splitReceipts") or []) if isinstance(s, dict)]
    not_split_list = [dict(n) for n in (target.get("notSplit") or []) if isinstance(n, dict)]
    take_list = [dict(t) for t in (target.get("takeReceipts") or []) if isinstance(t, dict)]
    not_taken_list = [dict(n) for n in (target.get("notTaken") or []) if isinstance(n, dict)]
    created_works_map: dict[str, JsonRecord] = {
        str(k): dict(v) for k, v in (target.get("createdWorks") or {}).items() if isinstance(v, dict)
    }
    take_keys_map: dict[str, str] = {
        str(k): str(v) for k, v in (target.get("takeKeys") or {}).items() if v
    }

    done_split_ids = {str(s.get("assetId")) for s in split_list if s.get("assetId")}
    recorded_not_split_ids = {str(n.get("assetId")) for n in not_split_list if n.get("assetId")}
    done_take_albums = {str(t.get("albumId")) for t in take_list if t.get("albumId")}
    not_taken_ids = {str(n.get("albumId")) for n in not_taken_list if n.get("albumId")}
    attempted_take_albums: set[str] = set()

    def _emit() -> None:
        target["archiveReceipts"] = arch_list
        target["splitReceipts"] = split_list
        target["notSplit"] = not_split_list
        target["takeReceipts"] = take_list
        target["notTaken"] = not_taken_list
        target["createdWorks"] = created_works_map
        target["takeKeys"] = take_keys_map
        if callable(on_progress):
            on_progress()

    for entry in arch_list:
        alb_id = str(entry.get("albumId") or "")
        if not alb_id:
            continue
        if not _entry_needs_processing(
            entry,
            done_split_ids,
            recorded_not_split_ids,
            done_take_albums,
            take_keys_map,
            not_taken_ids,
            include_not_taken=include_not_taken,
        ):
            continue
        batch_key = str(entry.get("batchKey") or f"{base_key}-{alb_id}")
        _run_entry_split_phase(
            app,
            entry,
            plan_id=plan_id,
            batch_key=batch_key,
            ask_id=ask_id,
            usage_map=usage_map,
            split_receipts=split_list,
            not_split=not_split_list,
            done_split_ids=done_split_ids,
            recorded_not_split_ids=recorded_not_split_ids,
            done_take_albums=done_take_albums,
            on_progress=_emit,
        )
        if alb_id not in done_take_albums and alb_id not in attempted_take_albums:
            attempted_take_albums.add(alb_id)
            _take_album_into_work(
                app,
                entry,
                split_list,
                created_works_map,
                take_keys_map,
                take_list,
                not_taken_list,
                base_key=base_key,
                ask_id=ask_id,
                on_progress=_emit,
                on_work_resolved=on_work_resolved,
            )
            if any(str(t.get("albumId") or "") == alb_id for t in take_list):
                done_take_albums.add(alb_id)

    _emit()


def _commit_round_has_pending(target: JsonRecord, *, include_not_taken: bool = True) -> bool:
    if not isinstance(target, dict):
        return False
    if target.get("takeKeys"):
        return True
    if include_not_taken and target.get("notTaken"):
        return True
    arch_list = target.get("archiveReceipts") or []
    done_split_ids = {str(s.get("assetId")) for s in (target.get("splitReceipts") or []) if isinstance(s, dict) and s.get("assetId")}
    recorded_not_split_ids = {str(n.get("assetId")) for n in (target.get("notSplit") or []) if isinstance(n, dict) and n.get("assetId")}
    done_take_albums = {str(t.get("albumId")) for t in (target.get("takeReceipts") or []) if isinstance(t, dict) and t.get("albumId")}
    not_taken_ids = {str(n.get("albumId")) for n in (target.get("notTaken") or []) if isinstance(n, dict) and n.get("albumId")}
    take_keys = dict(target.get("takeKeys") or {})
    for entry in arch_list:
        if isinstance(entry, dict) and _entry_needs_processing(
            entry,
            done_split_ids,
            recorded_not_split_ids,
            done_take_albums,
            take_keys,
            not_taken_ids,
            include_not_taken=include_not_taken,
        ):
            return True
    return False


def _commit_op(app: StudioApplication, value: JsonRecord) -> JsonRecord:
    scan_id, _, plan_id, _ = _resolve_scan_and_plan(app, scan_id=value.get("scanId"), plan_id=value.get("planId"))
    try:
        usage_map = _fresh_assets_in_use(app)
    except project_usage.UsageUnreadable as exc:
        raise DeskError(exc.status, exc.code, exc.message) from exc
    state_path, state = _load_desk_state(plan_id, scan_id)
    with _locked(state_path):
        state_path, state = _load_desk_state(plan_id, scan_id)
        _check_revision(state, value.get("expectedRevision"), required=True)
        commits = _ensure_commits_list(state)
        action = value["action"]
        if action == "undo":
            wanted_commit_id = value.get("commitId")
            wanted_receipt_id = value.get("receiptId")
            target_idx: int | None = None
            if wanted_commit_id:
                for i, c in enumerate(commits):
                    if c.get("commitId") == wanted_commit_id:
                        target_idx = i
                        break
                if target_idx is None:
                    raise DeskError(404, "commit_missing", "找不到要撤回的那一趟入库记录。")
            elif wanted_receipt_id:
                for i, c in enumerate(commits):
                    if any(r.get("receiptId") == wanted_receipt_id for r in (c.get("archiveReceipts") or [])):
                        target_idx = i
                        break
                if target_idx is None:
                    raise DeskError(404, "commit_missing", "找不到要撤回的那一趟入库记录。")
            elif commits:
                target_idx = len(commits) - 1

            undone_commit_id = None
            undone_receipt_id = None
            if target_idx is not None:
                target = commits[target_idx]
                undone_commit_id = target.get("commitId")
                undone_receipt_id = (target.get("archiveReceipts") or [{}])[0].get("receiptId") if target.get("archiveReceipts") else None
                _preflight_undo_commits(app, [target])

                def _save_undo_progress() -> None:
                    state["commits"] = commits
                    _sync_flat_receipts(state)
                    _save_json(state_path, state)

                reverted_works = _undo_commit_round(
                    app,
                    target,
                    undo_prefix=str(undone_commit_id or value.get("key") or undone_receipt_id or "desk"),
                    on_progress=_save_undo_progress,
                )
                _revert_created_works_in_state(state, reverted_works)
                commits.pop(target_idx)
            state["commits"] = commits
            _sync_flat_receipts(state)
            state.setdefault("lanes", {})["put"] = "done" if commits else "todo"
            _bump_and_save(state_path, state)
            desk_out = read_desk(app, scan_id=scan_id, plan_id=plan_id)
            return {
                "commitId": undone_commit_id,
                "receiptId": undone_receipt_id,
                "receipts": [],
                "archivedCount": 0,
                "notSplit": [],
                "notTaken": [],
                "desk": desk_out,
            }

        if action == "take":
            wanted_commit_id = value.get("commitId")
            targets: list[JsonRecord] = []
            if wanted_commit_id:
                matched = next((c for c in commits if c.get("commitId") == wanted_commit_id), None)
                if matched is None:
                    raise DeskError(404, "commit_missing", "找不到要补放的那一趟入库记录。")
                targets = [matched]
            elif commits:
                targets = [c for c in commits if _commit_round_has_pending(c, include_not_taken=True)]
                if not targets:
                    targets = [commits[-1]]
            else:
                raise DeskError(404, "commit_missing", "还没有可补放的入库记录。")

            def _persist_take_progress() -> None:
                state["commits"] = commits
                _sync_flat_receipts(state)
                _save_json(state_path, state)

            def _on_work_resolved(pending_id: str, real_work: dict[str, str]) -> None:
                _resolve_work_override_in_state(state, pending_id, real_work)

            for target in targets:
                _finish_commit_round_pending(
                    app,
                    plan_id,
                    target,
                    usage_map,
                    base_key=str(value.get("key") or target.get("commitId") or "desk"),
                    ask_id=value.get("askId"),
                    include_not_taken=True,
                    on_progress=_persist_take_progress,
                    on_work_resolved=_on_work_resolved,
                )

            _persist_take_progress()
            _bump_and_save(state_path, state)
            desk_out = read_desk(app, scan_id=scan_id, plan_id=plan_id)
            primary_target = targets[-1]
            arch_list = list(primary_target.get("archiveReceipts") or [])
            split_list = list(primary_target.get("splitReceipts") or [])
            primary_rcpt = arch_list[0]["receiptId"] if arch_list else None
            combined_not_split: list[JsonRecord] = []
            combined_not_taken: list[JsonRecord] = []
            for t in targets:
                combined_not_split.extend(list(t.get("notSplit") or []))
                combined_not_taken.extend(list(t.get("notTaken") or []))
            return {
                "commitId": primary_target.get("commitId"),
                "receiptId": primary_rcpt,
                "receipts": [
                    {"albumId": r["albumId"], "receiptId": r["receiptId"], "archivedCount": r["archivedCount"]}
                    for r in arch_list
                ],
                "archivedCount": sum(int(r.get("archivedCount") or 0) for r in arch_list),
                "longSplitJob": split_list[0]["receiptId"] if split_list else None,
                "notSplit": combined_not_split,
                "notTaken": combined_not_taken,
                "desk": desk_out,
            }

        def _persist_existing_pending() -> None:
            state["commits"] = commits
            _sync_flat_receipts(state)
            _save_json(state_path, state)

        def _on_work_resolved_existing(pending_id: str, real_work: dict[str, str]) -> None:
            _resolve_work_override_in_state(state, pending_id, real_work)

        # Item 1: finish any prior interrupted commit round before archiving remaining albums.
        resumed_rounds: list[JsonRecord] = []
        for prev_round in list(commits):
            if _commit_round_has_pending(prev_round, include_not_taken=True):
                _finish_commit_round_pending(
                    app,
                    plan_id,
                    prev_round,
                    usage_map,
                    base_key=str(prev_round.get("commitId") or value.get("key") or "desk"),
                    ask_id=value.get("askId"),
                    include_not_taken=True,
                    on_progress=_persist_existing_pending,
                    on_work_resolved=_on_work_resolved_existing,
                )
                resumed_rounds.append(prev_round)

        desk = read_desk(app, scan_id=scan_id, plan_id=plan_id)
        if value.get("albumId"):
            selected = [a for a in desk["albums"] if a["id"] == value["albumId"]]
            if not selected:
                raise DeskError(404, "album_missing", "找不到这本相册。")
            desk = {**desk, "albums": [{**selected[0], "checked": True}]}
        commit_id = f"commit-{stable_json_hash([plan_id, value.get('key') or _now_iso(), len(commits) + 1])[:16]}"
        round_entry: JsonRecord = {
            "commitId": commit_id,
            "archiveReceipts": [],
            "splitReceipts": [],
            "notSplit": [],
            "takeReceipts": [],
            "notTaken": [],
            "createdWorks": {},
            "takeKeys": {},
            "createdAt": _now_iso(),
        }
        round_added = False

        def _persist_commit_progress(
            ar: list[JsonRecord],
            sr: list[JsonRecord],
            ns: list[JsonRecord],
            tr: list[JsonRecord],
            nt: list[dict[str, str]],
            cw: dict[str, JsonRecord],
            tk: dict[str, str],
        ) -> None:
            nonlocal round_added
            round_entry["archiveReceipts"] = ar
            round_entry["splitReceipts"] = sr
            round_entry["notSplit"] = ns
            round_entry["takeReceipts"] = tr
            round_entry["notTaken"] = nt
            round_entry["createdWorks"] = cw
            round_entry["takeKeys"] = tk
            if not round_added:
                commits.append(round_entry)
                round_added = True
            state["commits"] = commits
            _sync_flat_receipts(state)
            _save_json(state_path, state)

        def _on_work_resolved(pending_id: str, real_work: dict[str, str]) -> None:
            _resolve_work_override_in_state(state, pending_id, real_work)

        (
            archive_rcpts,
            split_rcpts,
            not_split,
            take_rcpts,
            not_taken,
            created_works,
            take_keys,
        ) = _commit_albums(
            app,
            scan_id,
            plan_id,
            desk,
            state,
            usage_map,
            mode=str(value.get("mode") or "name"),
            key=str(value.get("key") or commit_id),
            ask_id=value.get("askId"),
            on_progress=_persist_commit_progress,
            on_work_resolved=_on_work_resolved,
        )
        if archive_rcpts or split_rcpts or not_split or take_rcpts or not_taken or created_works or take_keys:
            round_entry["archiveReceipts"] = archive_rcpts
            round_entry["splitReceipts"] = split_rcpts
            round_entry["notSplit"] = not_split
            round_entry["takeReceipts"] = take_rcpts
            round_entry["notTaken"] = not_taken
            round_entry["createdWorks"] = created_works
            round_entry["takeKeys"] = take_keys
            if not round_added:
                commits.append(round_entry)
                round_added = True
        state["commits"] = commits
        _sync_flat_receipts(state)
        state.setdefault("lanes", {})["put"] = "done" if commits else "todo"
        _bump_and_save(state_path, state)
    desk_out = read_desk(app, scan_id=scan_id, plan_id=plan_id)
    if not archive_rcpts and resumed_rounds:
        last_resumed = resumed_rounds[-1]
        r_arch = list(last_resumed.get("archiveReceipts") or [])
        r_split = list(last_resumed.get("splitReceipts") or [])
        return {
            "commitId": last_resumed.get("commitId"),
            "receiptId": r_arch[0]["receiptId"] if r_arch else None,
            "receipts": [
                {"albumId": r["albumId"], "receiptId": r["receiptId"], "archivedCount": r["archivedCount"]}
                for r in r_arch
            ],
            "archivedCount": sum(int(r.get("archivedCount") or 0) for r in r_arch),
            "longSplitJob": r_split[0]["receiptId"] if r_split else None,
            "splitReceipts": [
                {
                    "albumId": str(sr.get("albumId") or ""),
                    "assetId": str(sr.get("assetId") or ""),
                    "receiptId": str(sr.get("receiptId") or ""),
                    "parts": int(sr.get("parts") or 0),
                }
                for sr in r_split
                if isinstance(sr, dict)
            ],
            "notSplit": list(last_resumed.get("notSplit") or []),
            "notTaken": list(last_resumed.get("notTaken") or []),
            "desk": desk_out,
        }
    primary_rcpt = archive_rcpts[0]["receiptId"] if archive_rcpts else None
    return {
        "commitId": commit_id,
        "skippedAlbums": desk["skippedAlbums"],
        "receiptId": primary_rcpt,  # 仅作显示（第一本）
        "receipts": [
            {"albumId": r["albumId"], "receiptId": r["receiptId"], "archivedCount": r["archivedCount"]}
            for r in archive_rcpts
        ],
        "archivedCount": sum(r["archivedCount"] for r in archive_rcpts),
        "longSplitJob": split_rcpts[0]["receiptId"] if split_rcpts else None,
        "splitReceipts": [
            {
                "albumId": str(sr.get("albumId") or ""),
                "assetId": str(sr.get("assetId") or ""),
                "receiptId": str(sr.get("receiptId") or ""),
                "parts": int(sr.get("parts") or 0),
            }
            for sr in split_rcpts
            if isinstance(sr, dict)
        ],
        "notSplit": not_split,
        "notTaken": not_taken,
        "desk": desk_out,
    }


def _trash_op(app: StudioApplication, value: JsonRecord) -> JsonRecord:
    scan_id, scan, plan_id, _ = _resolve_scan_and_plan(app, scan_id=value.get("scanId"), plan_id=value.get("planId"))
    try:
        usage_map = _fresh_assets_in_use(app)
    except project_usage.UsageUnreadable as exc:
        raise DeskError(exc.status, exc.code, exc.message) from exc
    state_path, state = _load_desk_state(plan_id, scan_id)
    with _locked(state_path):
        state_path, state = _load_desk_state(plan_id, scan_id)
        _check_revision(state, value.get("expectedRevision"), required=True)
        action = value["action"]
        if action == "undo":
            rcpt_id = value.get("receiptId") or state.get("trashReceiptId")
            if rcpt_id:
                try:
                    footage_tiers.undo_tiers(rcpt_id, app=app)
                except footage_tiers.FootageTiersError as exc:
                    raise DeskError(exc.status, exc.code, exc.message) from exc
            state["trashReceiptId"] = None
            state.setdefault("lanes", {})["cut"] = "todo"
            _bump_and_save(state_path, state)
            desk_out = read_desk(app, scan_id=scan_id, plan_id=plan_id)
            return {
                "receiptId": rcpt_id,
                "trashedCount": 0,
                "freedBytes": 0,
                "cutMode": desk_out["cutMode"],
                "desk": desk_out,
            }

        desk = read_desk(app, scan_id=scan_id, plan_id=plan_id)
        res = _run_cut_tiers(
            app,
            scan,
            desk,
            usage_map,
            key=str(value.get("key") or f"desk-trash-{plan_id[:12]}"),
            ask_id=value.get("askId"),
        )
        state["trashReceiptId"] = res["receiptId"]
        state.setdefault("lanes", {})["cut"] = "done"
        _bump_and_save(state_path, state)
    desk_out = read_desk(app, scan_id=scan_id, plan_id=plan_id)
    return {**res, "desk": desk_out}


def apply_desk_all(
    app: StudioApplication,
    *,
    scan_id: str | None = None,
    job_id: str | None = None,
    plan_id: str | None = None,
    expected_revision: int | None = None,
    key: str | None = None,
    run_id: str | None = None,
    resume: bool = False,
) -> JsonRecord:
    """Execute the 3-step resumable transaction (answer -> archive -> trash/skip)."""
    resolved_scan_id, scan, resolved_plan_id, _ = _resolve_scan_and_plan(
        app, scan_id=scan_id, job_id=job_id, plan_id=plan_id
    )
    try:
        usage_map = _fresh_assets_in_use(app)
    except project_usage.UsageUnreadable as exc:
        raise DeskError(exc.status, exc.code, exc.message) from exc

    journal_path = _apply_all_path(resolved_plan_id)
    state_path, state = _load_desk_state(resolved_plan_id, resolved_scan_id)

    with _locked(journal_path):
        journal = _read_json_optional(journal_path)
        if resume:
            if journal is None:
                raise DeskError(404, "run_missing", "没有找到需要接着做的记录。")
            if run_id and journal.get("runId") != run_id:
                raise DeskError(409, "run_mismatch", "这次接着做的编号对不上。")
        else:
            if journal is not None and journal.get("state") == "done":
                if key and journal.get("key") == key:
                    return {
                        "runId": journal["runId"],
                        "skippedAlbums": journal["steps"]["archive"].get("skippedAlbums", []),
                        "steps": journal["steps"],
                        "desk": read_desk(app, scan_id=resolved_scan_id, plan_id=resolved_plan_id),
                    }
            if journal is not None and journal.get("state") in ("running", "failed", "undoing"):
                j_state = str(journal.get("state"))
                j_steps = journal.get("steps") if isinstance(journal.get("steps"), dict) else {}
                j_arch = j_steps.get("archive") if isinstance(j_steps.get("archive"), dict) else {}
                j_trash = j_steps.get("trash") if isinstance(j_steps.get("trash"), dict) else {}
                touched_files = (
                    j_state == "undoing"
                    or bool(j_arch.get("archiveReceipts"))
                    or bool(j_arch.get("splitReceipts"))
                    or bool(j_arch.get("takeReceipts"))
                    or bool(j_arch.get("takeKeys"))
                    or bool(j_trash.get("trashReceiptId"))
                    or j_arch.get("status") == "done"
                    or j_trash.get("status") == "done"
                )
                if touched_files:
                    err = DeskError(409, "run_unfinished", "上次弄到一半停了，请先接着做或全部撤回。")
                    err.run_id = str(journal.get("runId") or "")
                    err.phase = "undoing" if j_state == "undoing" else "running"
                    raise err
            _check_revision(state, expected_revision, required=True)
            desk_initial = read_desk(app, scan_id=resolved_scan_id, plan_id=resolved_plan_id)
            effective_run_id = run_id or f"all-{stable_json_hash([resolved_plan_id, key or _now_iso()])[:16]}"
            journal = {
                "schemaVersion": 1,
                "runId": effective_run_id,
                "key": key or effective_run_id,
                "planId": resolved_plan_id,
                "scanId": resolved_scan_id,
                "baseRevision": int(state.get("revision") or 0),
                "cutMode": desk_initial["cutMode"],
                "state": "running",
                "steps": {
                    "answer": {"status": "pending"},
                    "archive": {"status": "pending"},
                    "trash": {"status": "pending"},
                },
                "revertedSteps": [],
                "createdAt": _now_iso(),
                "updatedAt": _now_iso(),
            }
            _save_json(journal_path, journal)

        # Step 1: fill unanswered questions with defaultOption
        if journal["steps"]["answer"].get("status") != "done":
            journal["steps"]["answer"]["status"] = "running"
            journal["updatedAt"] = _now_iso()
            _save_json(journal_path, journal)
            try:
                desk_now = read_desk(app, scan_id=resolved_scan_id, plan_id=resolved_plan_id)
                scan_rows = [r for r in scan["items"] if isinstance(r, dict) and r.get("media_type") != "metadata"]
                name_lookup_now = _build_name_lookup(_load_plan_fresh(resolved_plan_id))
                with _locked(state_path):
                    state_path, state = _load_desk_state(resolved_plan_id, resolved_scan_id)
                    prior_answers = dict(state.get("answers") or {})
                    prior_ask_complete = bool(state.get("askComplete"))
                    prior_answer_undo = dict(state.get("answerUndo") or {})
                    answers = dict(prior_answers)
                    answer_undo = dict(prior_answer_undo)
                    _register_questions(state, desk_now["questions"])
                    fresh_plan = _load_plan_fresh(resolved_plan_id)
                    manual_edits: list[JsonRecord] = []
                    filled_qids: list[str] = []
                    for q in desk_now["questions"]:
                        qid = str(q["id"])
                        if qid not in answers:
                            default_opt = q["defaultOption"]
                            kind_fields = ("picture", "confirmed") if q["kind"] == "name" else ("place",) if q["kind"] == "day" else ("date",)
                            if qid not in answer_undo:
                                answer_undo[qid] = _snapshot_manual_fields(fresh_plan, q["assetIds"], kind_fields)
                            answers[qid] = {"value": default_opt, "by": "ai"}
                            manual_edits.extend(
                                _build_question_manual_edits(q, default_opt, scan_rows, name_lookup_now, answer_undo.get(qid))
                            )
                            filled_qids.append(qid)
                    state["answers"] = answers
                    state["answerUndo"] = answer_undo
                    state["askComplete"] = True
                    state.setdefault("lanes", {})["ask"] = "done"
                    if manual_edits:
                        _sync_name_plan_manual(resolved_plan_id, resolved_scan_id, manual_edits)
                    _bump_and_save(state_path, state)
                journal["steps"]["answer"] = {
                    "status": "done",
                    "priorAnswers": prior_answers,
                    "priorAskComplete": prior_ask_complete,
                    "priorAnswerUndo": prior_answer_undo,
                    "filledQuestions": filled_qids,
                }
                journal["updatedAt"] = _now_iso()
                _save_json(journal_path, journal)
            except Exception as exc:
                journal["state"] = "failed"
                journal["steps"]["answer"]["status"] = "failed"
                journal["steps"]["answer"]["error"] = str(exc)
                journal["updatedAt"] = _now_iso()
                _save_json(journal_path, journal)
                raise

        # Step 2: archive checked albums, split long videos, and take into works (persist every step)
        if journal["steps"]["archive"].get("status") != "done":
            arch_step = journal["steps"]["archive"]
            arch_step["status"] = "running"
            existing_ar = list(arch_step.get("archiveReceipts") or [])
            existing_sr = list(arch_step.get("splitReceipts") or [])
            existing_ns = list(arch_step.get("notSplit") or [])
            existing_tr = list(arch_step.get("takeReceipts") or [])
            existing_nt = list(arch_step.get("notTaken") or [])
            existing_cw = dict(arch_step.get("createdWorks") or {})
            existing_tk = dict(arch_step.get("takeKeys") or {})
            journal["updatedAt"] = _now_iso()
            _save_json(journal_path, journal)

            def _persist_all_archive(
                ar: list[JsonRecord],
                sr: list[JsonRecord],
                ns: list[JsonRecord],
                tr: list[JsonRecord],
                nt: list[dict[str, str]],
                cw: dict[str, JsonRecord],
                tk: dict[str, str],
            ) -> None:
                journal["steps"]["archive"].update({
                    "archiveReceipts": ar,
                    "splitReceipts": sr,
                    "notSplit": ns,
                    "takeReceipts": tr,
                    "notTaken": nt,
                    "createdWorks": cw,
                    "takeKeys": tk,
                })
                journal["updatedAt"] = _now_iso()
                _save_json(journal_path, journal)
                with _locked(state_path):
                    _, cur_state = _load_desk_state(resolved_plan_id, resolved_scan_id)
                    cur_commits = _ensure_commits_list(cur_state)
                    cid = f"{journal['runId']}-commit"
                    existing_entry = next((c for c in cur_commits if c.get("commitId") == cid), None)
                    if existing_entry is None:
                        existing_entry = {"commitId": cid, "createdAt": _now_iso()}
                        cur_commits.append(existing_entry)
                    existing_entry["archiveReceipts"] = ar
                    existing_entry["splitReceipts"] = sr
                    existing_entry["notSplit"] = ns
                    existing_entry["takeReceipts"] = tr
                    existing_entry["notTaken"] = nt
                    existing_entry["createdWorks"] = cw
                    existing_entry["takeKeys"] = tk
                    cur_state["commits"] = cur_commits
                    _sync_flat_receipts(cur_state)
                    _save_json(state_path, cur_state)

            def _resolve_work_all(pending_id: str, real_work: dict[str, str]) -> None:
                with _locked(state_path):
                    _, cur_state = _load_desk_state(resolved_plan_id, resolved_scan_id)
                    if _resolve_work_override_in_state(cur_state, pending_id, real_work):
                        _save_json(state_path, cur_state)

            try:
                desk_now = read_desk(app, scan_id=resolved_scan_id, plan_id=resolved_plan_id)
                state_path, state = _load_desk_state(resolved_plan_id, resolved_scan_id)
                (
                    archive_rcpts,
                    split_rcpts,
                    not_split,
                    take_rcpts,
                    not_taken,
                    created_works,
                    take_keys,
                ) = _commit_albums(
                    app,
                    resolved_scan_id,
                    resolved_plan_id,
                    desk_now,
                    state,
                    usage_map,
                    mode="name",
                    key=f"{journal['runId']}-archive",
                    already_done_receipts=existing_ar,
                    already_done_splits=existing_sr,
                    already_done_not_split=existing_ns,
                    already_done_takes=existing_tr,
                    already_done_not_taken=existing_nt,
                    already_done_created_works=existing_cw,
                    already_done_take_keys=existing_tk,
                    on_progress=_persist_all_archive,
                    on_work_resolved=_resolve_work_all,
                )
                with _locked(state_path):
                    state_path, state = _load_desk_state(resolved_plan_id, resolved_scan_id)
                    cur_commits = _ensure_commits_list(state)
                    cid = f"{journal['runId']}-commit"
                    existing_entry = next((c for c in cur_commits if c.get("commitId") == cid), None)
                    if existing_entry is None and (archive_rcpts or split_rcpts or not_split or take_rcpts or not_taken or created_works or take_keys):
                        existing_entry = {"commitId": cid, "createdAt": _now_iso()}
                        cur_commits.append(existing_entry)
                    if existing_entry is not None:
                        existing_entry["archiveReceipts"] = archive_rcpts
                        existing_entry["splitReceipts"] = split_rcpts
                        existing_entry["notSplit"] = not_split
                        existing_entry["takeReceipts"] = take_rcpts
                        existing_entry["notTaken"] = not_taken
                        existing_entry["createdWorks"] = created_works
                        existing_entry["takeKeys"] = take_keys
                    state["commits"] = cur_commits
                    _sync_flat_receipts(state)
                    state.setdefault("lanes", {})["put"] = "done"
                    _bump_and_save(state_path, state)
                journal["steps"]["archive"] = {
                    "status": "done",
                    "skippedAlbums": desk_now["skippedAlbums"],
                    "archiveReceipts": archive_rcpts,
                    "splitReceipts": split_rcpts,
                    "notSplit": not_split,
                    "takeReceipts": take_rcpts,
                    "notTaken": not_taken,
                    "createdWorks": created_works,
                    "takeKeys": take_keys,
                }
                journal["updatedAt"] = _now_iso()
                _save_json(journal_path, journal)
            except Exception as exc:
                journal["state"] = "failed"
                journal["steps"]["archive"]["status"] = "failed"
                journal["steps"]["archive"]["error"] = str(exc)
                journal["updatedAt"] = _now_iso()
                _save_json(journal_path, journal)
                raise

        # Step 3: trash or skip cut items
        if journal["steps"]["trash"].get("status") != "done":
            journal["steps"]["trash"]["status"] = "running"
            journal["updatedAt"] = _now_iso()
            _save_json(journal_path, journal)
            try:
                desk_now = read_desk(app, scan_id=resolved_scan_id, plan_id=resolved_plan_id)
                trash_res = _run_cut_tiers(
                    app,
                    scan,
                    desk_now,
                    usage_map,
                    key=f"{journal['runId']}-trash",
                )
                with _locked(state_path):
                    state_path, state = _load_desk_state(resolved_plan_id, resolved_scan_id)
                    state["trashReceiptId"] = trash_res.get("receiptId")
                    state.setdefault("lanes", {})["cut"] = "done"
                    _bump_and_save(state_path, state)
                journal["steps"]["trash"] = {
                    "status": "done",
                    "trashReceiptId": trash_res.get("receiptId"),
                    "trashedCount": trash_res.get("trashedCount", 0),
                    "cutMode": trash_res.get("cutMode"),
                }
                journal["updatedAt"] = _now_iso()
                _save_json(journal_path, journal)
            except Exception as exc:
                journal["state"] = "failed"
                journal["steps"]["trash"]["status"] = "failed"
                journal["steps"]["trash"]["error"] = str(exc)
                journal["updatedAt"] = _now_iso()
                _save_json(journal_path, journal)
                raise

        journal["state"] = "done"
        journal["updatedAt"] = _now_iso()
        _save_json(journal_path, journal)

    return {
        "runId": journal["runId"],
        "skippedAlbums": journal["steps"]["archive"].get("skippedAlbums", []),
        "steps": journal["steps"],
        "desk": read_desk(app, scan_id=resolved_scan_id, plan_id=resolved_plan_id),
    }


def _revert_desk_manual_edits(plan_id: str, scan_id: str, state: JsonRecord) -> None:
    """Restore any name_plan manual fields recorded by desk answers or album edits."""
    manual_edits: list[JsonRecord] = []
    for snap in (state.get("answerUndo") or {}).values():
        if isinstance(snap, dict):
            for aid, fields in snap.items():
                if isinstance(fields, dict):
                    manual_edits.append({"assetId": aid, **fields})
    for snap in (state.get("albumUndo") or {}).values():
        if isinstance(snap, dict):
            for aid, fields in snap.items():
                if isinstance(fields, dict):
                    manual_edits.append({"assetId": aid, **fields})
    if manual_edits:
        _sync_name_plan_manual(plan_id, scan_id, manual_edits)


def undo_desk_all(
    app: StudioApplication,
    *,
    plan_id: str,
    run_id: str | None = None,
    expected_revision: int | None = None,
    key: str | None = None,
) -> JsonRecord:
    """Revert apply_desk_all OR lane-by-lane commits in reverse: trash -> archive (splits first) -> answers."""
    journal_path = _apply_all_path(plan_id)
    with _locked(journal_path):
        journal = _read_json_optional(journal_path)
        if run_id:
            if journal is None:
                raise DeskError(404, "run_missing", "没找到要撤回的记录。")
            if journal.get("runId") != run_id:
                raise DeskError(409, "run_mismatch", "这次撤回的编号对不上。")
            scan_id = str(journal["scanId"])
        else:
            # Optional runId: work for both apply_all runs and lane-by-lane completions!
            _, _, resolved_plan_id, name_plan = _resolve_scan_and_plan(app, plan_id=plan_id)
            if journal is not None and journal.get("scanId"):
                scan_id = str(journal["scanId"])
            elif isinstance(name_plan, dict) and name_plan.get("scanId"):
                scan_id = str(name_plan["scanId"])
            else:
                raise DeskError(404, "plan_missing", "找不到这次整理的扫描记录。")
            plan_id = resolved_plan_id
        try:
            _fresh_assets_in_use(app)
        except project_usage.UsageUnreadable as exc:
            raise DeskError(exc.status, exc.code, exc.message) from exc

        state_path, state = _load_desk_state(plan_id, scan_id)
        if journal is None or journal.get("state") != "undone":
            _check_revision(state, expected_revision, required=True)

        effective_run_id = run_id or (str(journal.get("runId")) if isinstance(journal, dict) and journal.get("runId") else None)
        reverted: list[str] = list(journal.get("revertedSteps") or []) if isinstance(journal, dict) else []

        # Preflight ALL takes across merged journal & state.commits BEFORE touching trash or any file!
        state_commits_now = _ensure_commits_list(state)
        matching_cid = f"{effective_run_id}-commit" if effective_run_id else None
        matching_state_commit = (
            next((c for c in state_commits_now if c.get("commitId") == matching_cid), None)
            if matching_cid
            else None
        )
        preflight_targets: list[JsonRecord] = []
        if isinstance(journal, dict) and "archive" not in reverted:
            arch_step_pre = journal.get("steps", {}).get("archive") or {}
            preflight_targets.append(_merge_commit_round_records(arch_step_pre, matching_state_commit))
        for c in state_commits_now:
            if run_id and effective_run_id and c.get("commitId") != matching_cid:
                continue
            if matching_state_commit is not None and c is matching_state_commit:
                continue
            preflight_targets.append(c)
        _preflight_undo_commits(app, preflight_targets)

        if isinstance(journal, dict) and (run_id or journal.get("state") in ("running", "failed", "done", "undoing")):
            journal["state"] = "undoing"
            journal["updatedAt"] = _now_iso()
            _save_json(journal_path, journal)

        # Reverse Step 3: trash / skip (from journal AND/OR lane-by-lane state.trashReceiptId)
        trash_ids_to_undo: list[str] = []
        if isinstance(journal, dict):
            ts = journal.get("steps", {}).get("trash") or {}
            if "trash" not in reverted and (ts.get("status") == "done" or ts.get("trashReceiptId")):
                if ts.get("trashReceiptId"):
                    trash_ids_to_undo.append(str(ts["trashReceiptId"]))
        if state.get("trashReceiptId") and str(state["trashReceiptId"]) not in trash_ids_to_undo:
            trash_ids_to_undo.append(str(state["trashReceiptId"]))

        if trash_ids_to_undo or (isinstance(journal, dict) and "trash" not in reverted and (journal.get("steps", {}).get("trash") or {}).get("status") == "done"):
            for rcpt_id in reversed(trash_ids_to_undo):
                try:
                    footage_tiers.undo_tiers(rcpt_id, app=app)
                except footage_tiers.FootageTiersError as exc:
                    raise DeskError(exc.status, exc.code, exc.message) from exc
            with _locked(state_path):
                state_path, state = _load_desk_state(plan_id, scan_id)
                state["trashReceiptId"] = None
                state.setdefault("lanes", {})["cut"] = "todo"
                _bump_and_save(state_path, state)
            if "trash" not in reverted:
                reverted.append("trash")
            if isinstance(journal, dict):
                journal["revertedSteps"] = reverted
                journal["updatedAt"] = _now_iso()
                _save_json(journal_path, journal)

        # Reverse Step 2: merge journal.steps.archive with state.commits entry before undoing (Item 5).
        if isinstance(journal, dict):
            arch_step = journal.get("steps", {}).get("archive") or {}
            cid = f"{effective_run_id}-commit"
            with _locked(state_path):
                state_path, state = _load_desk_state(plan_id, scan_id)
                cur_state_commit = next(
                    (c for c in _ensure_commits_list(state) if c.get("commitId") == cid),
                    None,
                )
            merged_arch = _merge_commit_round_records(arch_step, cur_state_commit)
            has_j_arch = (
                arch_step.get("status") == "done"
                or bool(merged_arch.get("takeKeys"))
                or bool(merged_arch.get("takeReceipts"))
                or bool(merged_arch.get("createdWorks"))
                or bool(merged_arch.get("splitReceipts"))
                or bool(merged_arch.get("archiveReceipts"))
            )
            if "archive" not in reverted and has_j_arch:
                def _save_journal_undo() -> None:
                    journal["steps"]["archive"].update(merged_arch)
                    _save_json(journal_path, journal)
                    with _locked(state_path):
                        _, cur_st = _load_desk_state(plan_id, scan_id)
                        cur_cs = _ensure_commits_list(cur_st)
                        for c_item in cur_cs:
                            if c_item.get("commitId") == cid:
                                c_item.update(merged_arch)
                                cur_st["commits"] = cur_cs
                                _sync_flat_receipts(cur_st)
                                _save_json(state_path, cur_st)
                                break

                reverted_works = _undo_commit_round(
                    app,
                    merged_arch,
                    undo_prefix=str(effective_run_id or "desk"),
                    on_progress=_save_journal_undo,
                )
                journal["steps"]["archive"].update(merged_arch)
                with _locked(state_path):
                    state_path, state = _load_desk_state(plan_id, scan_id)
                    _revert_created_works_in_state(state, reverted_works)
                    commits = [c for c in _ensure_commits_list(state) if c.get("commitId") != cid]
                    state["commits"] = commits
                    _sync_flat_receipts(state)
                    state.setdefault("lanes", {})["put"] = "done" if commits else "todo"
                    _bump_and_save(state_path, state)
                if "archive" not in reverted:
                    reverted.append("archive")
                journal["revertedSteps"] = reverted
                journal["updatedAt"] = _now_iso()
                _save_json(journal_path, journal)
            if effective_run_id:
                _undo_orphan_run_journals(app, str(effective_run_id))

        # When no run_id given, also undo any remaining lane-by-lane commits in reverse order!
        if not run_id:
            with _locked(state_path):
                state_path, state = _load_desk_state(plan_id, scan_id)
                commits = _ensure_commits_list(state)
                if commits:
                    def _save_lane_undo() -> None:
                        state["commits"] = commits
                        _sync_flat_receipts(state)
                        _save_json(state_path, state)

                    for target in reversed(list(commits)):
                        cid = target.get("commitId")
                        reverted_works = _undo_commit_round(
                            app,
                            target,
                            undo_prefix=str(cid or "desk"),
                            on_progress=_save_lane_undo,
                        )
                        _revert_created_works_in_state(state, reverted_works)
                        commits.pop()
                        _save_lane_undo()
                    state.setdefault("lanes", {})["put"] = "todo"
                    _bump_and_save(state_path, state)
                    if "archive" not in reverted:
                        reverted.append("archive")

        # Reverse Step 1: restore prior answers, manual edits, and todo lane
        ans_step = (journal.get("steps", {}).get("answer") or {}) if isinstance(journal, dict) else {}
        if isinstance(journal, dict) and "answer" not in reverted and (ans_step.get("status") == "done" or "priorAnswers" in ans_step):
            with _locked(state_path):
                state_path, state = _load_desk_state(plan_id, scan_id)
                _revert_desk_manual_edits(plan_id, scan_id, state)
                state["answers"] = dict(ans_step.get("priorAnswers") or {})
                state["answerUndo"] = dict(ans_step.get("priorAnswerUndo") or {})
                state["askComplete"] = bool(ans_step.get("priorAskComplete", False))
                state.setdefault("lanes", {})["ask"] = "todo"
                _bump_and_save(state_path, state)
            if "answer" not in reverted:
                reverted.append("answer")
            journal["revertedSteps"] = reverted
            journal["updatedAt"] = _now_iso()
            _save_json(journal_path, journal)
        elif not run_id:
            with _locked(state_path):
                state_path, state = _load_desk_state(plan_id, scan_id)
                if state.get("answers") or state.get("answerUndo") or state.get("albumUndo") or state.get("askComplete") or state.get("keptIds"):
                    _revert_desk_manual_edits(plan_id, scan_id, state)
                    state["answers"] = {}
                    state["answerUndo"] = {}
                    state["albumUndo"] = {}
                    state["askComplete"] = False
                    kept_to_clear = [str(x) for x in (state.get("keptIds") or [])]
                    if kept_to_clear:
                        _sync_name_plan_manual(
                            plan_id, scan_id,
                            [{"assetId": aid, "tier": None} for aid in kept_to_clear],
                        )
                        state["keptIds"] = []
                    state.setdefault("lanes", {})["ask"] = "todo"
                    _bump_and_save(state_path, state)
                    if "answer" not in reverted:
                        reverted.append("answer")

        # Always clear keptIds (and their manual tier override) on full undo, even when a journal exists.
        if not run_id:
            with _locked(state_path):
                state_path, state = _load_desk_state(plan_id, scan_id)
                kept_to_clear = [str(x) for x in (state.get("keptIds") or [])]
                if kept_to_clear:
                    _sync_name_plan_manual(
                        plan_id, scan_id,
                        [{"assetId": aid, "tier": None} for aid in kept_to_clear],
                    )
                    state["keptIds"] = []
                    _bump_and_save(state_path, state)

        if isinstance(journal, dict) and (run_id or journal.get("state") in ("running", "failed", "done", "undoing")):
            journal["state"] = "undone"
            journal["updatedAt"] = _now_iso()
            _save_json(journal_path, journal)

    return {
        "runId": effective_run_id,
        "revertedSteps": reverted,
        "desk": read_desk(app, scan_id=scan_id, plan_id=plan_id),
    }


def _parse_told_ref(scope: str, target_ref: str) -> tuple[str | None, str | None]:
    """Return (plan_id, asset_id) for desk-backed told_sentence references."""
    if not isinstance(target_ref, str):
        return None, None
    if "/" in target_ref:
        parts = target_ref.split("/")
        if len(parts) != 2 or not _HEX64_RE.fullmatch(parts[0]) or not parts[1] or parts[1] in (".", ".."):
            return None, None
        return parts[0], parts[1]
    if _HEX64_RE.fullmatch(target_ref):
        return target_ref, None
    return None, None


def _told_target(app: StudioApplication, scope: str, target_ref: str) -> JsonRecord | None:
    """Build a told_sentence target projection directly from the live inbox desk."""
    plan_id, asset_id = _parse_told_ref(scope, target_ref)
    if not plan_id:
        return None
    desk = read_desk(app, plan_id=plan_id)
    scan_id = desk["scanId"]
    fields: JsonRecord = {}
    by_map: dict[str, str] = {}
    default_month: int | None = None

    if scope == "ask":
        for q in desk["questions"]:
            qid = str(q["id"])
            q_kind = q["kind"]
            f_kind = "what" if q_kind == "name" else ("day" if q_kind == "day" else "date")
            meta_date = str((q.get("meta") or {}).get("date") or "")
            f_entry: JsonRecord = {
                "key": qid,
                "no": int(q["no"]),
                "name": str(q.get("shortName") or qid),
                "kind": f_kind,
                "value": "" if q.get("answer") is None else q.get("answer"),
                "assetIds": list(q.get("assetIds") or []),
                "options": list(q.get("options") or []),
            }
            if len(meta_date) == 8 and meta_date.isdigit():
                mo = int(meta_date[4:6])
                dy = int(meta_date[6:8])
                f_entry["month"] = mo
                f_entry["day"] = dy
                f_entry["date"] = f"{meta_date[:4]}-{meta_date[4:6]}-{meta_date[6:8]}"
                if default_month is None:
                    default_month = mo
            fields[qid] = f_entry
            if q.get("answeredBy"):
                by_map[qid] = str(q["answeredBy"])
        return {
            "targetRef": target_ref,
            "scope": scope,
            "revision": int(desk["revision"]),
            "month": default_month,
            "fields": fields,
            "options": {},
            "by": by_map,
            "_deskBacked": True,
            "_deskPlanId": plan_id,
            "_deskScanId": scan_id,
        }

    if scope == "put":
        batches: list[JsonRecord] = []
        for alb in desk["albums"]:
            bid = str(alb["id"])
            if asset_id and bid != asset_id:
                continue
            label = str(alb.get("place") or bid)
            day_label = str(alb.get("dayLabel") or "")
            alb_date = str(alb.get("date") or "")
            aliases = [a for a in (label, day_label, bid) if a]
            b_entry: JsonRecord = {
                "id": bid,
                "label": label,
                "aliases": aliases,
                "options": [
                    (o.get("title") if isinstance(o, dict) else str(o))
                    for o in (alb.get("toOptions") or [])
                ] + ["新建一件作品", "只入库，不放进作品"],
            }
            if len(alb_date) == 8 and alb_date.isdigit():
                b_entry["month"] = int(alb_date[4:6])
                b_entry["day"] = int(alb_date[6:8])
                b_entry["date"] = _format_iso_date(alb_date)
            batches.append(b_entry)
            to_val = alb.get("toWork")
            to_title = to_val.get("title", "") if isinstance(to_val, dict) else (str(to_val) if to_val else "")
            fields[f"{bid}:place"] = {
                "key": f"{bid}:place",
                "name": f"{label}地点",
                "kind": "place",
                "value": str(alb.get("place") or ""),
            }
            fields[f"{bid}:event"] = {
                "key": f"{bid}:event", "name": f"{label}事件", "kind": "event",
                "value": str(alb.get("event") or ""),
            }
            fields[f"{bid}:date"] = {
                "key": f"{bid}:date", "name": f"{label}拍摄日期", "kind": "date",
                "value": _format_iso_date(alb_date),
            }
            fields[f"{bid}:time"] = {
                "key": f"{bid}:time", "name": f"{label}拍摄时间", "kind": "time",
                "value": str(alb.get("time") or ""),
            }
            fields[f"{bid}:seq"] = {
                "key": f"{bid}:seq", "name": f"{label}从几号排起", "kind": "seq",
                "value": alb.get("seqStart"),
            }
            fields[f"{bid}:memo"] = {
                "key": f"{bid}:memo",
                "name": f"{label}备注",
                "kind": "memo",
                "value": str(alb.get("memo") or ""),
            }
            fields[f"{bid}:to"] = {
                "key": f"{bid}:to",
                "name": f"{label}去向",
                "kind": "to",
                "value": to_title,
                "options": b_entry["options"],
            }
        return {
            "targetRef": target_ref,
            "scope": scope,
            "revision": int(desk["revision"]),
            "fields": fields,
            "selectedBatch": asset_id,
            "batches": batches,
            "options": {},
            "by": by_map,
            "_deskBacked": True,
            "_deskPlanId": plan_id,
            "_deskScanId": scan_id,
        }

    if scope == "one":
        if not asset_id:
            return None
        found_item: JsonRecord | None = None
        found_album: JsonRecord | None = None
        for alb in desk["albums"]:
            for sc in alb.get("scenes") or []:
                for it in sc.get("items") or []:
                    if str(it.get("assetId")) == asset_id:
                        found_item = it
                        found_album = alb
                        break
                if found_item is not None:
                    break
            if found_item is not None:
                break
        if found_item is not None and found_album is not None:
            scene_opts = [
                str(sc.get("name") or "")
                for sc in (found_album.get("scenes") or [])
                if sc.get("name")
            ]
            fields = {
                "place": {"key": "place", "name": "地点", "kind": "place", "value": str(found_item.get("place") or "")},
                "event": {"key": "event", "name": "事件", "kind": "event", "value": str(found_item.get("event") or "")},
                "what": {"key": "what", "name": "画面", "kind": "what", "value": str(found_item.get("what") or "")},
                "date": {"key": "date", "name": "拍摄日期", "kind": "date", "value": str(found_item.get("date") or "")},
                "time": {"key": "time", "name": "拍摄时间", "kind": "time", "value": str(found_item.get("time") or "")},
                "seq": {"key": "seq", "name": "序号", "kind": "seq", "value": found_item.get("seq")},
                "scene": {
                    "key": "scene",
                    "name": "场景",
                    "kind": "scene",
                    "value": str(found_item.get("scene") or ""),
                    **({"options": scene_opts} if scene_opts else {}),
                },
                "tags": {"key": "tags", "name": "标签", "kind": "tags", "value": list(found_item.get("tags") or [])},
                "memo": {"key": "memo", "name": "备注", "kind": "memo", "value": str(found_album.get("memo") or "")},
            }
            return {
                "targetRef": target_ref,
                "scope": scope,
                "revision": int(desk["revision"]),
                "fields": fields,
                "options": {"scenes": scene_opts} if scene_opts else {},
                "by": by_map,
                "_deskBacked": True,
                "_deskPlanId": plan_id,
                "_deskScanId": scan_id,
                "_deskAlbumId": found_album["id"],
                "_deskAssetId": asset_id,
            }

        found_q = next(
            (q for q in desk["questions"] if asset_id in [str(x) for x in (q.get("assetIds") or [])]),
            None,
        )
        if found_q is None:
            raise DeskError(404, "target_missing", "没找到这个素材。")

        _, scan_doc, _, name_plan = _resolve_scan_and_plan(app, scan_id=scan_id, plan_id=plan_id)
        name_lookup = _build_name_lookup(name_plan)
        scan_row = next(
            (r for r in (scan_doc.get("items") or []) if isinstance(r, dict) and _item_asset_id(r) == asset_id),
            {},
        )
        entry = name_lookup.get(asset_id) or {}
        if found_q.get("kind") == "name" and found_q.get("answer") not in (None, ""):
            what_val = str(found_q["answer"])
        else:
            what_val = str(entry.get("picture") or scan_row.get("what") or "")
        place_val = str(_item_place(scan_row, entry) if scan_row else (entry.get("place") or ""))
        if not place_val and found_q.get("kind") == "day" and found_q.get("answer") not in (None, ""):
            place_val = str(found_q["answer"])
        scene_val = str(entry.get("scene") or "")
        scene_opts = list(dict.fromkeys(
            str(sc.get("name") or "")
            for alb in desk["albums"]
            for sc in (alb.get("scenes") or [])
            if sc.get("name")
        ))
        if scene_val and scene_val not in scene_opts:
            scene_opts.append(scene_val)
        tags_val = list(entry.get("tags") or [])
        fields = {
            "place": {"key": "place", "name": "地点", "kind": "place", "value": place_val},
            "event": {"key": "event", "name": "事件", "kind": "event", "value": str(entry.get("event") or "")},
            "what": {"key": "what", "name": "画面", "kind": "what", "value": what_val},
            "date": {"key": "date", "name": "拍摄日期", "kind": "date", "value": _format_iso_date(_item_date(scan_row, entry))},
            "time": {"key": "time", "name": "拍摄时间", "kind": "time", "value": str(entry.get("time") or "")},
            "seq": {"key": "seq", "name": "序号", "kind": "seq", "value": entry.get("manualSeq")},
            "scene": {
                "key": "scene",
                "name": "场景",
                "kind": "scene",
                "value": scene_val,
                **({"options": scene_opts} if scene_opts else {}),
            },
            "tags": {"key": "tags", "name": "标签", "kind": "tags", "value": tags_val},
            "memo": {"key": "memo", "name": "备注", "kind": "memo", "value": ""},
        }
        return {
            "targetRef": target_ref,
            "scope": scope,
            "revision": int(desk["revision"]),
            "fields": fields,
            "options": {"scenes": scene_opts} if scene_opts else {},
            "by": by_map,
            "_deskBacked": True,
            "_deskPlanId": plan_id,
            "_deskScanId": scan_id,
            "_deskQuestionId": str(found_q["id"]),
            "_deskQuestionKind": str(found_q["kind"]),
            "_deskAssetId": asset_id,
        }

    return None


def _apply_told_fields(
    app: StudioApplication,
    scope: str,
    target_ref: str,
    applied: list[JsonRecord],
) -> tuple[int, JsonRecord]:
    """Write told_sentence edits through the same desk ops as button clicks, returning (new_rev, undo_data)."""
    plan_id, asset_id = _parse_told_ref(scope, target_ref)
    if not plan_id:
        raise DeskError(422, "invalid_target", "目标编号无效。")
    desk_before = read_desk(app, plan_id=plan_id)
    scan_id = desk_before["scanId"]
    _, state_before = _load_desk_state(plan_id, scan_id)
    plan_before = _load_plan_fresh(plan_id)
    undo_data: JsonRecord = {"planId": plan_id, "scanId": scan_id, "scope": scope}

    if scope == "ask":
        q_by_id = {str(q["id"]): q for q in desk_before["questions"]}
        ans_payload: JsonRecord = {}
        fill_rest = False
        undo_questions: JsonRecord = {}
        for item in applied:
            key = str(item["key"])
            if key == "rest":
                fill_rest = True
                continue
            q = q_by_id.get(key)
            if q is None:
                continue
            kind_fields = ("picture", "confirmed") if q["kind"] == "name" else ("place",) if q["kind"] == "day" else ("date",)
            undo_questions[key] = {
                "hadAnswer": key in (state_before.get("answers") or {}),
                "priorAnswer": (state_before.get("answers") or {}).get(key),
                "priorManual": _snapshot_manual_fields(plan_before, q["assetIds"], kind_fields),
            }
            ans_payload[key] = item["to"]
        if fill_rest:
            for q in desk_before["questions"]:
                qid = str(q["id"])
                if qid not in ans_payload and qid not in (state_before.get("answers") or {}):
                    kind_fields = ("picture", "confirmed") if q["kind"] == "name" else ("place",) if q["kind"] == "day" else ("date",)
                    undo_questions[qid] = {
                        "hadAnswer": False,
                        "priorAnswer": None,
                        "priorManual": _snapshot_manual_fields(plan_before, q["assetIds"], kind_fields),
                    }
        undo_data["questions"] = undo_questions
        if ans_payload:
            _answer_op(app, {"scanId": scan_id, "planId": plan_id, "action": "set", "answers": ans_payload})
        if fill_rest:
            _answer_op(app, {"scanId": scan_id, "planId": plan_id, "action": "fill_rest"})
        desk_after = read_desk(app, scan_id=scan_id, plan_id=plan_id)
        return int(desk_after["revision"]), undo_data

    if scope == "put":
        _, scan_doc_put, _, _ = _resolve_scan_and_plan(app, scan_id=scan_id, plan_id=plan_id)
        scan_rows_put = [r for r in (scan_doc_put.get("items") or []) if isinstance(r, dict) and r.get("media_type") != "metadata"]
        alb_by_id = {str(a["id"]): a for a in desk_before["albums"]}
        by_album: dict[str, JsonRecord] = {}
        undo_albums: JsonRecord = {}
        raw_overrides = state_before.get("albumOverrides") or {}
        for item in applied:
            key = str(item["key"])
            if ":" not in key:
                continue
            bid, sub = key.split(":", 1)
            alb = alb_by_id.get(bid)
            if alb is None:
                continue
            ov_before = raw_overrides.get(bid) if isinstance(raw_overrides.get(bid), dict) else {}
            rec = undo_albums.setdefault(bid, {"fields": {}, "priorManual": {}})
            patch = by_album.setdefault(bid, {"scanId": scan_id, "planId": plan_id, "albumId": bid})
            if sub in ("place", "event", "date", "time", "seq"):
                ov_key = "seqStart" if sub == "seq" else sub
                rec["fields"][ov_key] = (ov_before.get(ov_key), ov_key in ov_before)
                owners, _ = _plan_album_seq(alb["memberIds"], scan_rows_put, None)
                snap = _snapshot_manual_fields(plan_before, owners, (sub,))
                for maid, fvals in snap.items():
                    rec["priorManual"].setdefault(maid, {}).update(fvals)
                patch[ov_key] = item["to"]
            elif sub == "memo":
                rec["fields"]["memo"] = (ov_before["memo"] if "memo" in ov_before else None, "memo" in ov_before)
                patch["memo"] = item["to"]
            elif sub == "to":
                rec["fields"]["toWork"] = (ov_before["toWork"] if "toWork" in ov_before else None, "toWork" in ov_before)
                spoken = str(item["to"] or "").strip()
                if not spoken or "只入库" in spoken or "不放进" in spoken:
                    patch["toWork"] = None
                else:
                    matched = next(
                        (o for o in (alb.get("toOptions") or []) if isinstance(o, dict) and o.get("title") == spoken),
                        None,
                    )
                    patch["toWork"] = {"id": matched["id"]} if matched is not None else {"newTitle": spoken}
        undo_data["albums"] = undo_albums
        for patch in by_album.values():
            _album_op(app, patch)
        desk_after = read_desk(app, scan_id=scan_id, plan_id=plan_id)
        return int(desk_after["revision"]), undo_data

    if scope == "one":
        if not asset_id:
            raise DeskError(422, "invalid_target", "缺少素材编号。")
        alb = next((a for a in desk_before["albums"] if asset_id in (a.get("memberIds") or [])), None)
        if alb is not None:
            bid = str(alb["id"])
            ov_before = (state_before.get("albumOverrides") or {}).get(bid) or {}
            ie_before = (ov_before.get("itemEdits") or {}).get(asset_id) if isinstance(ov_before.get("itemEdits"), dict) else {}
            item_edit: JsonRecord = {"assetId": asset_id}
            patch: JsonRecord = {"scanId": scan_id, "planId": plan_id, "albumId": bid}
            undo_one: JsonRecord = {
                "albumId": bid,
                "assetId": asset_id,
                "priorItemEdit": {},
                "priorManual": {},
                "priorMemo": None,
            }
            manual_fields: list[str] = []
            for item in applied:
                key = str(item["key"])
                if key == "memo":
                    undo_one["priorMemo"] = (ov_before["memo"] if "memo" in ov_before else None, "memo" in ov_before)
                    patch["memo"] = item["to"]
                elif key in ("what", "place", "event", "date", "time", "seq", "scene", "tags"):
                    undo_one["priorItemEdit"][key] = (
                        ie_before[key] if isinstance(ie_before, dict) and key in ie_before else None,
                        isinstance(ie_before, dict) and key in ie_before,
                    )
                    item_edit[key] = item["to"]
                    if key == "what":
                        manual_fields.extend(["picture", "confirmed"])
                    else:
                        manual_fields.append(key)
            if manual_fields:
                undo_one["priorManual"] = _snapshot_manual_fields(plan_before, [asset_id], tuple(dict.fromkeys(manual_fields)))
            if len(item_edit) > 1:
                patch["itemEdit"] = item_edit
            undo_data["one"] = undo_one
            _album_op(app, patch)
            desk_after = read_desk(app, scan_id=scan_id, plan_id=plan_id)
            return int(desk_after["revision"]), undo_data

        found_q = next(
            (q for q in desk_before["questions"] if asset_id in [str(x) for x in (q.get("assetIds") or [])]),
            None,
        )
        if found_q is None:
            raise DeskError(404, "target_missing", "没找到这个素材。")

        qid = str(found_q["id"])
        q_kind = str(found_q.get("kind") or "")
        answers_before = state_before.get("answers") or {}
        prior_manual_map: dict[str, JsonRecord] = {}

        def _merge_manual_snap(asset_ids: list[str], field_names: tuple[str, ...]) -> None:
            snap = _snapshot_manual_fields(plan_before, asset_ids, field_names)
            for maid, fvals in snap.items():
                cur = prior_manual_map.setdefault(maid, {})
                for fname, fval in fvals.items():
                    cur.setdefault(fname, fval)

        answered_question = False
        what_answer: JsonValue = None
        manual_edit: JsonRecord = {"assetId": asset_id}
        manual_fields_q: list[str] = []
        touched_memo = False
        for item in applied:
            key = str(item["key"])
            if key == "what":
                if q_kind == "name":
                    answered_question = True
                    what_answer = item["to"]
                    _merge_manual_snap([str(x) for x in (found_q.get("assetIds") or [])], ("picture", "confirmed"))
                else:
                    manual_edit["picture"] = str(item["to"] or "").strip()
                    manual_edit["confirmed"] = True
                    manual_fields_q.extend(["picture", "confirmed"])
            elif key == "place":
                manual_edit["place"] = str(item["to"] or "").strip()
                manual_fields_q.append("place")
            elif key == "event":
                manual_edit["event"] = str(item["to"] or "").strip()
                manual_fields_q.append("event")
            elif key == "date":
                raw_d = item["to"]
                manual_edit["date"] = str(raw_d).replace("-", "") if isinstance(raw_d, str) and raw_d.strip() else None
                manual_fields_q.append("date")
            elif key == "time":
                raw_tm = item["to"]
                manual_edit["time"] = str(raw_tm).strip() if isinstance(raw_tm, str) and raw_tm.strip() else None
                manual_fields_q.append("time")
            elif key == "seq":
                manual_edit["seq"] = item["to"] if isinstance(item["to"], int) and not isinstance(item["to"], bool) else None
                manual_fields_q.append("seq")
            elif key == "scene":
                manual_edit["scene"] = str(item["to"] or "").strip()
                manual_fields_q.append("scene")
            elif key == "tags":
                manual_edit["tags"] = list(item["to"] or [])
                manual_fields_q.append("tags")
            elif key == "memo":
                touched_memo = True

        if manual_fields_q:
            _merge_manual_snap([asset_id], tuple(dict.fromkeys(manual_fields_q)))

        if answered_question:
            _answer_op(app, {"scanId": scan_id, "planId": plan_id, "action": "set", "answers": {qid: what_answer}})
        if len(manual_edit) > 1:
            _sync_name_plan_manual(plan_id, scan_id, [manual_edit])
        if (len(manual_edit) > 1 or touched_memo) and not answered_question:
            state_path, st_cur = _load_desk_state(plan_id, scan_id)
            with _locked(state_path):
                state_path, st_cur = _load_desk_state(plan_id, scan_id)
                _bump_and_save(state_path, st_cur)

        undo_data["scope"] = "ask"
        undo_data["questions"] = {
            qid: {
                "hadAnswer": qid in answers_before,
                "priorAnswer": answers_before.get(qid),
                "priorManual": prior_manual_map,
            }
        }
        desk_after = read_desk(app, scan_id=scan_id, plan_id=plan_id)
        return int(desk_after["revision"]), undo_data

    raise DeskError(422, "invalid_scope", "不支持这个范围。")


def _restore_told_fields(app: StudioApplication, undo_data: JsonRecord) -> int:
    """Restore ONLY the fields touched by one told_sentence apply (never overwrites whole plan)."""
    plan_id = str(undo_data["planId"])
    scan_id = str(undo_data["scanId"])
    scope = str(undo_data["scope"])
    state_path, state = _load_desk_state(plan_id, scan_id)
    manual_edits: list[JsonRecord] = []
    with _locked(state_path):
        state_path, state = _load_desk_state(plan_id, scan_id)
        if scope == "ask":
            answers = dict(state.get("answers") or {})
            for qid, rec in (undo_data.get("questions") or {}).items():
                if rec.get("hadAnswer"):
                    answers[qid] = rec.get("priorAnswer")
                else:
                    answers.pop(qid, None)
                for aid, fields in (rec.get("priorManual") or {}).items():
                    manual_edits.append({"assetId": aid, **fields})
            state["answers"] = answers
        elif scope == "put":
            overrides = dict(state.get("albumOverrides") or {})
            for bid, rec in (undo_data.get("albums") or {}).items():
                ov = dict(overrides.get(bid) or {})
                for fname, (old_val, had_key) in (rec.get("fields") or {}).items():
                    if had_key:
                        ov[fname] = old_val
                    else:
                        ov.pop(fname, None)
                overrides[bid] = ov
                for aid, fields in (rec.get("priorManual") or {}).items():
                    manual_edits.append({"assetId": aid, **fields})
            state["albumOverrides"] = overrides
        elif scope == "one":
            one = undo_data.get("one") or {}
            bid = str(one.get("albumId") or "")
            aid = str(one.get("assetId") or "")
            overrides = dict(state.get("albumOverrides") or {})
            ov = dict(overrides.get(bid) or {})
            if one.get("priorMemo") is not None:
                old_val, had_key = one["priorMemo"]
                if had_key:
                    ov["memo"] = old_val
                else:
                    ov.pop("memo", None)
            if one.get("priorItemEdit"):
                item_edits = dict(ov.get("itemEdits") or {})
                cur = dict(item_edits.get(aid) or {})
                for fname, (old_val, had_key) in one["priorItemEdit"].items():
                    if had_key:
                        cur[fname] = old_val
                    else:
                        cur.pop(fname, None)
                if cur:
                    item_edits[aid] = cur
                else:
                    item_edits.pop(aid, None)
                ov["itemEdits"] = item_edits
            overrides[bid] = ov
            state["albumOverrides"] = overrides
            for maid, fields in (one.get("priorManual") or {}).items():
                manual_edits.append({"assetId": maid, **fields})
        if manual_edits:
            _sync_name_plan_manual(plan_id, scan_id, manual_edits)
        _bump_and_save(state_path, state)
        return int(state["revision"])


def _preview_op(app: StudioApplication, value: JsonRecord) -> JsonRecord:
    """Read-only name preview backed by the exact same rename_media_file renderer."""
    from types import SimpleNamespace
    from intake import desk_naming
    from media_ops.rename_media_file import preview_names

    scan_id, scan_doc, plan_id, name_plan = _resolve_scan_and_plan(
        app, scan_id=value.get("scanId"), plan_id=value.get("planId")
    )
    scan_rows = [r for r in (scan_doc.get("items") or []) if isinstance(r, dict) and r.get("media_type") != "metadata"]
    desk = read_desk(app, scan_id=scan_id, plan_id=plan_id)
    fields = value.get("fields") if isinstance(value.get("fields"), dict) else {}
    album_id = value.get("albumId")
    asset_id = value.get("assetId")

    target_ids: list[str] = []
    if album_id:
        alb = next((a for a in desk["albums"] if a["id"] == album_id), None)
        if alb is None:
            raise DeskError(404, "target_missing", "找不到这本相册。")
        target_ids = list(alb.get("memberIds") or [])
    elif asset_id:
        target_ids = [str(asset_id)]
    else:
        raise DeskError(422, "invalid_target", "缺少预览目标。")

    manual_drafts: list[JsonRecord] = []
    seq_start: int | None = None
    seq_cleared = False
    if "seq" in fields:
        raw_s = fields["seq"]
        if raw_s is None or (isinstance(raw_s, str) and not raw_s.strip()):
            seq_cleared = True
        else:
            ok, norm_s = desk_naming.validate_field("seq", raw_s)
            if not ok or not isinstance(norm_s, int):
                raise DeskError(422, "invalid_naming", str(norm_s))
            seq_start = norm_s

    base_edit: JsonRecord = {}
    for src_key, dst_key in (("place", "place"), ("event", "event"), ("what", "picture"), ("picture", "picture")):
        if src_key in fields and isinstance(fields[src_key], str):
            raw_v = fields[src_key].strip()
            if raw_v:
                ok, cleaned = desk_naming.validate_field(dst_key, raw_v)
                if not ok:
                    raise DeskError(422, "invalid_naming", str(cleaned))
                base_edit[dst_key] = cleaned
            else:
                base_edit[dst_key] = ""
    if "date" in fields:
        raw_d = fields["date"]
        if raw_d is None or (isinstance(raw_d, str) and not raw_d.strip()):
            base_edit["date"] = None
        else:
            iso_in = _format_iso_date(str(raw_d)) if isinstance(raw_d, str) and re.fullmatch(r"\d{8}", raw_d.strip()) else raw_d
            ok, norm_d = desk_naming.validate_field("date", iso_in)
            if not ok or not norm_d:
                raise DeskError(422, "invalid_naming", str(norm_d))
            base_edit["date"] = norm_d.replace("-", "")
    if "time" in fields:
        raw_t = fields["time"]
        if raw_t is None or (isinstance(raw_t, str) and not raw_t.strip()):
            base_edit["time"] = None
        else:
            ok, norm_t = desk_naming.validate_field("time", raw_t)
            if not ok or not norm_t:
                raise DeskError(422, "invalid_naming", str(norm_t))
            base_edit["time"] = norm_t

    seq_by_id: dict[str, int | None] = {}
    if album_id:
        if seq_cleared:
            _, seq_by_id = _plan_album_seq(target_ids, scan_rows, None)
        elif seq_start is not None:
            _, seq_by_id = _plan_album_seq(target_ids, scan_rows, seq_start)
    else:
        if seq_cleared:
            seq_by_id = {aid: None for aid in target_ids}
        elif seq_start is not None:
            seq_by_id = {aid: seq_start for aid in target_ids}

    for aid in target_ids:
        row_edit: JsonRecord = {"assetId": aid, **base_edit}
        if aid in seq_by_id:
            row_edit["seq"] = seq_by_id[aid]
        if len(row_edit) > 1:
            manual_drafts.append(row_edit)

    batch_id = name_plan.get("batchId") if isinstance(name_plan, dict) else None
    rendered = preview_names(
        scan_id,
        batchId=batch_id,
        manual=manual_drafts,
        ctx=SimpleNamespace(app=app),
        show_missing=True,
    )
    by_id = {n["assetId"]: n for n in rendered["names"]}
    scoped_names = [by_id[aid] for aid in target_ids if aid in by_id]
    first_name = scoped_names[0]["name"] if scoped_names else ""
    scoped_notices = [
        {"assetId": n["assetId"], "message": n["seqNotice"]}
        for n in scoped_names
        if n.get("seqNotice")
    ]
    return {
        "name": first_name,
        "names": [{"assetId": n["assetId"], "name": n["name"], "seq": n.get("seq"), "seqNotice": n.get("seqNotice", "")} for n in scoped_names],
        "seqNotices": scoped_notices,
    }


def _handle_desk(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "footage.desk":
            data = read_desk(
                ctx.app,
                scan_id=value.get("scanId"),
                job_id=value.get("jobId"),
                plan_id=value.get("planId"),
            )
        elif op == "footage.desk.answer":
            data = _answer_op(ctx.app, value)
        elif op == "footage.desk.album":
            data = _album_op(ctx.app, value)
        elif op == "footage.desk.preview":
            data = _preview_op(ctx.app, value)
        elif op == "footage.desk.keep":
            data = _keep_op(ctx.app, value)
        elif op == "footage.desk.commit":
            data = _commit_op(ctx.app, value)
        elif op == "footage.desk.trash":
            data = _trash_op(ctx.app, value)
        elif op == "footage.desk.apply_all":
            data = apply_desk_all(
                ctx.app,
                scan_id=value.get("scanId"),
                job_id=value.get("jobId"),
                plan_id=value.get("planId"),
                expected_revision=value.get("expectedRevision"),
                key=value.get("key"),
                run_id=value.get("runId"),
                resume=bool(value.get("resume")),
            )
        elif op == "footage.desk.undo_all":
            data = undo_desk_all(
                ctx.app,
                plan_id=value["planId"],
                run_id=value.get("runId"),
                expected_revision=value.get("expectedRevision"),
                key=value.get("key"),
            )
        else:
            return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
        return 200, {"ok": True, "data": data}
    except DeskError as exc:
        if exc.code == "stale_revision":
            try:
                _, _, pid, _ = _resolve_scan_and_plan(ctx.app, scan_id=value.get("scanId"), plan_id=value.get("planId"))
                _, st = _load_desk_state(pid, value.get("scanId") or "")
                return _stale_error(int(st.get("revision") or 0))
            except Exception:
                return _stale_error(0)
        err_payload: JsonRecord = {"code": exc.code, "message": str(exc)}
        if exc.code == "run_unfinished":
            if getattr(exc, "run_id", None):
                err_payload["runId"] = exc.run_id
            if getattr(exc, "phase", None):
                err_payload["phase"] = exc.phase
        return exc.status, {"ok": False, "error": err_payload}
    except project_usage.UsageUnreadable as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有读取素材的权限。"}}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return 503, {"ok": False, "error": {"code": "desk_unavailable", "message": "整理台暂时没读到，原来的文件没有动。"}}


def footage_bindings():
    """Register the 8 footage.desk* operations (3 approval-gated, 5 agent/read-only)."""
    text = {"type": "string", "minLength": 1, "maxLength": 256}
    nullable_text = {"type": ["string", "null"]}
    integer = {"type": "integer", "minimum": 0}
    revision = {"type": ["integer", "string"]}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}
    errors = {code: failure for code in ("400", "403", "404", "409", "422", "428", "503", "507")}

    def ok(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    common_ref = {
        "scanId": text,
        "jobId": text,
        "planId": text,
        "expectedRevision": integer,
        "key": text,
        "revision": revision,
    }

    yield {
        "op": "footage.desk",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"scanId": text, "jobId": text, "planId": text, "key": text, "revision": revision},
        },
        "responses": {"200": ok("scanId", "planId", "revision", "cutMode", "naming", "reading", "counts", "lanes", "questions", "albums", "cutItems", "cleanBox", "goneItems"), **errors},
    }, _handle_desk

    yield {
        "op": "footage.desk.answer",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["action"],
            "properties": {
                **common_ref,
                "action": {"type": "string", "enum": ["set", "fill_rest", "complete", "reopen"]},
                "answers": {"type": "object"},
            },
        },
        "responses": {"200": ok("scanId", "planId", "revision", "counts", "questions"), **errors},
    }, _handle_desk

    yield {
        "op": "footage.desk.album",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["albumId"],
            "properties": {
                **common_ref,
                "albumId": text,
                "checked": {"type": "boolean"},
                "toWork": {"type": ["object", "string", "null"]},
                "place": {"type": "string", "maxLength": 120},
                "event": {"type": "string", "maxLength": 120},
                "date": nullable_text,
                "time": nullable_text,
                "seqStart": {"type": ["integer", "string", "null"]},
                "seq": {"type": ["integer", "string", "null"]},
                "memo": {"type": "string", "maxLength": 1000},
                "longMode": {"type": "string", "enum": ["cut", "whole"]},
                "longVideo": {"type": "object"},
                "itemEdit": {"type": "object"},
            },
        },
        "responses": {"200": ok("scanId", "planId", "revision", "albums"), **errors},
    }, _handle_desk

    yield {
        "op": "footage.desk.preview",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **common_ref,
                "albumId": text,
                "assetId": text,
                "fields": {"type": "object"},
            },
        },
        "responses": {"200": ok("name", "names", "seqNotices"), **errors},
    }, _handle_desk

    yield {
        "op": "footage.desk.keep",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["assetId", "kept"],
            "properties": {
                **common_ref,
                "assetId": text,
                "kept": {"type": "boolean"},
            },
        },
        "responses": {"200": ok("scanId", "planId", "revision", "counts", "cutItems"), **errors},
    }, _handle_desk

    yield {
        "op": "footage.desk.commit",
        "authorization": "approval",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["action"],
            "properties": {
                **common_ref,
                "action": {"type": "string", "enum": ["commit", "undo", "take"]},
                "mode": {"type": "string", "enum": ["name", "keep"]},
                "albumId": {"type": "string", "minLength": 1},
                "commitId": nullable_text,
                "receiptId": nullable_text,
                "askId": nullable_text,
            },
        },
        "responses": {"200": ok("receiptId", "archivedCount", "desk"), **errors},
    }, _handle_desk

    yield {
        "op": "footage.desk.trash",
        "authorization": "approval",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["action"],
            "properties": {
                **common_ref,
                "action": {"type": "string", "enum": ["trash", "undo"]},
                "receiptId": nullable_text,
                "askId": nullable_text,
            },
        },
        "responses": {"200": ok("receiptId", "trashedCount", "freedBytes", "cutMode", "desk"), **errors},
    }, _handle_desk

    yield {
        "op": "footage.desk.apply_all",
        "authorization": "approval",
        "cost": False,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **common_ref,
                "runId": text,
                "resume": {"type": "boolean"},
            },
        },
        "responses": {"200": ok("runId", "steps", "desk"), **errors},
    }, _handle_desk

    yield {
        "op": "footage.desk.undo_all",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["planId"],
            "properties": {
                "planId": text,
                "runId": nullable_text,
                "expectedRevision": integer,
                "key": text,
                "revision": revision,
            },
        },
        "responses": {"200": ok("runId", "revertedSteps", "desk"), **errors},
    }, _handle_desk


__all__ = [
    "apply_desk_all",
    "footage_bindings",
    "read_desk",
    "undo_desk_all",
]

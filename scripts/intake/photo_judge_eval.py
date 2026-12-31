#!/usr/bin/env python3
"""Reference-set collection, offline prompt-version evaluation, comparison, and activation."""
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

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import random
import re
import shutil
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from atomic_write import write_bytes_atomic, write_json_atomic
from intake import footage_tiers, phone_port, photos_album_pull, photos_triage, photos_viewing
from media import stable_json_hash
from runtime_paths import local_media_root
from studio.script_sheet.desk_port import DeskUnreadable


SCHEMA_VERSION = 1
MIN_CASES_FOR_ACTIVATE = 30
CUT_FP_WARN_NUMERATOR = 2
CUT_FP_WARN_DENOMINATOR = 100
NO_SAMPLE_LABEL = "没有样本"

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_SAFE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")


def _eval_root(media_root: str | Path | None = None) -> Path:
    return local_media_root(media_root) / ".desk-state" / "photo-judge-eval"


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_ts(raw: JsonValue) -> float:
    dt = photos_triage._parse_datetime(raw)
    if dt is None:
        return float("-inf")
    return dt.timestamp()


def _case_key(source_kind: str, local_identifier: str) -> tuple[str, str]:
    return (source_kind, local_identifier)


def _case_id_for(source_kind: str, local_identifier: str) -> str:
    digest = hashlib.sha256(f"{source_kind}\0{local_identifier}".encode("utf-8")).hexdigest()[:24]
    return f"case-{digest}"


def _ensure_private_dir_chain(base: Path, *parts: str) -> Path:
    cur = base
    for part in parts:
        cur = cur / part
        try:
            st = cur.lstat()
        except FileNotFoundError:
            cur.mkdir(mode=0o700)
            os.chmod(cur, 0o700)
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise OSError(f"refusing non-directory or symlink: {cur.name}")
        os.chmod(cur, 0o700)
    return cur


def _write_private_json(path: Path, data: JsonValue) -> None:
    if path.is_symlink():
        raise OSError("refusing symlink target")
    write_json_atomic(path, data, mode=0o600, fsync=True, cleanup="error")
    os.chmod(path, 0o600)


def _write_private_bytes(path: Path, data: bytes) -> None:
    if path.is_symlink():
        raise OSError("refusing symlink target")
    write_bytes_atomic(path, data, mode=0o600, fsync=True, cleanup="error")
    os.chmod(path, 0o600)


def _read_json_strict(path: Path) -> tuple[JsonValue | None, str | None]:
    """Read regular JSON file strictly (BE-11: missing != symlink/unreadable)."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "unreadable"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None, "unreadable"
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, "unreadable"


def _check_parent_dirs_readable(base: Path, *parts: str) -> str | None:
    """Return 'missing', 'unreadable', or None if all directory parts exist as real dirs."""
    cur = base
    for part in parts:
        cur = cur / part
        try:
            st = cur.lstat()
        except FileNotFoundError:
            return "missing"
        except OSError:
            return "unreadable"
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return "unreadable"
    return None


def _dir_looks_like_broken_batch(entry: Path) -> bool:
    try:
        for child in entry.iterdir():
            if child.name in ("decisions", "viewing", "batch.json", "raw-items.json"):
                return True
        return False
    except OSError:
        return True


def _validate_case_record(row: JsonValue) -> JsonRecord | None:
    if not isinstance(row, Mapping):
        return None
    if row.get("set", "practice") not in ("practice", "exam"):
        return None
    if not photos_triage._valid_phone_fields(row):
        return None
    source_kind = row.get("sourceKind")
    lid = row.get("localIdentifier")
    suggested_tier = row.get("suggestedTier")
    human_tier = row.get("humanTier")
    preview_sha = row.get("previewSha256")
    preview_name = row.get("previewFilename")
    decided_at = row.get("decidedAt")
    batch_id = row.get("batchId")
    if (
        source_kind not in photos_triage.VALID_SOURCE_KINDS
        or not isinstance(lid, str) or not lid
        or suggested_tier not in photos_triage.ALL_VALID_TIERS
        or human_tier not in photos_triage.ALL_VALID_TIERS
        or not isinstance(preview_sha, str) or not _HEX64_RE.fullmatch(preview_sha)
        or not isinstance(preview_name, str) or not preview_name
        or not isinstance(decided_at, str) or not decided_at
        or not isinstance(batch_id, str) or not batch_id
    ):
        return None
    mod_date = row.get("modificationDate")
    if mod_date is not None and not isinstance(mod_date, str):
        return None
    trip_id = row.get("tripId")
    if trip_id is not None and not isinstance(trip_id, str):
        return None
    creation_date = row.get("creationDate")
    if creation_date is not None and not isinstance(creation_date, str):
        return None
    override_reason = row.get("overrideReason")
    if not isinstance(override_reason, str):
        return None
    prompt_version = row.get("promptVersion")
    if not isinstance(prompt_version, str):
        return None
    if not isinstance(row.get("reviewMode"), str) or row["reviewMode"] not in photos_triage.VALID_REVIEW_MODES:
        return None

    case_id = row.get("caseId")
    if not isinstance(case_id, str) or not case_id:
        case_id = _case_id_for(source_kind, lid)

    def _opt_int(val: JsonValue) -> int | None:
        return val if type(val) is int and val > 0 else None

    def _opt_float(val: JsonValue) -> float | None:
        return float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None

    return {
        "caseId": case_id,
        **{k: row[k] for k in ("directRevision", "originalSha256", "set") if k in row},
        "sourceKind": source_kind,
        "localIdentifier": lid,
        "modificationDate": mod_date,
        "suggestedTier": suggested_tier,
        **{k: row[k] for k in ("shownTier", "toEdit") if k in row},
        "humanTier": human_tier,
        "overrideReason": override_reason,
        "promptVersion": prompt_version,
        "tripId": trip_id,
        "creationDate": creation_date,
        "previewFilename": preview_name,
        "previewSha256": preview_sha,
        "batchId": batch_id,
        "decidedAt": decided_at,
        "reviewMode": row["reviewMode"],
        "suggestedReason": str(row.get("suggestedReason") or ""),
        "mediaType": str(row.get("mediaType") or "image"),
        "isLivePhoto": bool(row.get("isLivePhoto", False)),
        "previewWidth": _opt_int(row.get("previewWidth")),
        "previewHeight": _opt_int(row.get("previewHeight")),
        "pixelWidth": _opt_int(row.get("pixelWidth")),
        "pixelHeight": _opt_int(row.get("pixelHeight")),
        "durationSec": _opt_float(row.get("durationSec")),
        "burstIdentifier": row.get("burstIdentifier") if isinstance(row.get("burstIdentifier"), str) and row.get("burstIdentifier") else None,
        **({"favorite": True} if row.get("favorite") is True else {}),
        **({"madeAlbum": True} if row.get("madeAlbum") is True else {}),
        **({"place": row["place"].strip()} if isinstance(row.get("place"), str) and row["place"].strip() else {}),
    }


def _load_cases_file(root: Path) -> tuple[list[JsonRecord] | None, str | None, str | None]:
    """Return (cases, cases_sha256, error_code) where error_code is None, 'missing', or 'unreadable'."""
    parent_state = _check_parent_dirs_readable(root, ".desk-state", "photo-judge-eval")
    if parent_state is not None:
        return None, None, parent_state
    cases_path = _eval_root(root) / "cases.json"
    doc, err = _read_json_strict(cases_path)
    if err is not None:
        return None, None, err
    if not isinstance(doc, dict) or type(doc.get("schemaVersion")) is not int or doc["schemaVersion"] != SCHEMA_VERSION:
        return None, None, "unreadable"
    raw_cases = doc.get("cases")
    if not isinstance(raw_cases, list):
        return None, None, "unreadable"
    cases: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for row in raw_cases:
        clean = _validate_case_record(row)
        if clean is None:
            return None, None, "unreadable"
        key = _case_key(clean["sourceKind"], clean["localIdentifier"])
        if key in seen_keys:
            return None, None, "unreadable"
        seen_keys.add(key)
        cases.append(clean)
    cases.sort(key=lambda c: (c["sourceKind"], c["localIdentifier"]))
    cases_sha = stable_json_hash(cases)
    stored_sha = doc.get("casesSha256")
    if stored_sha is not None and stored_sha != cases_sha:
        return None, None, "unreadable"
    return cases, cases_sha, None


def _read_batch_prompt_version(batch_dir: Path, batch: Mapping[str, JsonValue]) -> str:
    raw = batch.get("judgePromptVersion")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    run_doc, err = _read_json_strict(batch_dir / "viewing" / "run.json")
    if err is None and isinstance(run_doc, dict):
        pv = run_doc.get("promptVersion")
        if isinstance(pv, str) and pv.strip():
            return pv.strip()
    return ""


def _decision_rank(rec: Mapping[str, JsonValue]) -> tuple[float, str, str]:
    return (
        _parse_ts(rec.get("decidedAt")),
        str(rec.get("batchId") or ""),
        str(rec.get("decidedAt") or ""),
    )


def _eval_preview_path(eval_root: Path, preview_sha: str) -> Path:
    return eval_root / "previews" / f"{preview_sha}.jpg"


def _verify_saved_preview(eval_root: Path, preview_sha: str) -> tuple[bytes | None, str | None]:
    if not isinstance(preview_sha, str) or not _HEX64_RE.fullmatch(preview_sha):
        return None, "preview_unreadable"
    path = _eval_preview_path(eval_root, preview_sha)
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None, "preview_missing"
    except OSError:
        return None, "preview_unreadable"
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None, "preview_unreadable"
    try:
        data = path.read_bytes()
    except OSError:
        return None, "preview_unreadable"
    if not data or hashlib.sha256(data).hexdigest() != preview_sha:
        return None, "preview_unreadable"
    return data, None


def _check_splits(rows):
    assigned = {}
    conflicts = set()
    for row in rows:
        split = row.get("set", "practice")
        if split not in ("practice", "exam"):
            raise ValueError("未知分集")
        for field in ("tripId", "previewSha256", "originalSha256"):
            value = row.get(field)
            if value:
                prior = assigned.setdefault((field, value), row)
                if prior.get("set", "practice") != split:
                    conflicts.update([prior.get("tripId") or "无趟号", row.get("tripId") or "无趟号"])
    if conflicts:
        raise ValueError("练习与考试冲突的趟号：" + "、".join(sorted(conflicts)))


def _assign_splits(rows, exam_trips):
    if exam_trips is not None:
        unknown = set(exam_trips) - {r["tripId"] for r in rows}
        if unknown:
            raise ValueError("指定的考试趟不存在")
        for row in rows:
            row["set"] = "exam" if row["tripId"] in exam_trips else "practice"
    _check_splits(rows)


def collect_cases(
    *,
    exam_trips=None,
    media_root: str | Path | None = None,
) -> JsonRecord:
    """Collect latest submitted decisions from triage batches into .desk-state/photo-judge-eval/."""
    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        return {
            "ok": False,
            "code": "disk_disconnected",
            "message": "素材盘未挂载或已断开，无法收集对照集。",
        }

    triage_root = photos_triage._triage_root(root)
    if triage_root.is_symlink() or (triage_root.exists() and not triage_root.is_dir()):
        return {
            "ok": False,
            "code": "triage_root_unreadable",
            "message": "分档目录不可读，无法收集对照集。",
        }

    try:
        eval_root = _ensure_private_dir_chain(root, ".desk-state", "photo-judge-eval")
        previews_dir = _ensure_private_dir_chain(eval_root, "previews")
    except OSError:
        return {
            "ok": False,
            "code": "eval_dir_unwritable",
            "message": "对照集目录不可写或存在非法链接，已停止。",
        }

    lock_path = eval_root / ".eval.lock"
    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
        if not acquired:
            return {
                "ok": False,
                "code": "busy",
                "message": "对照集正被另一个操作占用，请稍后再试。",
            }

        existing_list, _, existing_err = _load_cases_file(root)
        if existing_err == "unreadable":
            return {
                "ok": False,
                "code": "cases_unreadable",
                "message": "已有对照集文件损坏或不可读，拒绝覆盖。",
            }

        existing_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for row in existing_list or ():
            existing_by_key[_case_key(row["sourceKind"], row["localIdentifier"])] = dict(row)

        merged_by_key: dict[tuple[str, str], dict[str, Any]] = {
            k: dict(v) for k, v in existing_by_key.items()
        }
        exam_ids = {r["tripId"] for r in existing_by_key.values() if r.get("set") == "exam"}
        pending_previews: dict[str, bytes] = {}
        unreadable_batches: list[dict[str, str]] = []
        scanned_batches = 0
        skipped_ineligible = 0
        missing_preview_count = 0

        entries: list[Path] = []
        if triage_root.exists():
            try:
                entries = sorted(triage_root.iterdir(), key=lambda p: p.name)
            except OSError:
                return {
                    "ok": False,
                    "code": "triage_root_unreadable",
                    "message": "分档目录无法遍历，已停止收集对照集。",
                }

        for entry in entries:
            if entry.name.startswith("."):
                continue
            if entry.is_symlink():
                unreadable_batches.append({"batchId": entry.name, "reason": "batch_unreadable"})
                continue
            if not entry.is_dir():
                continue

            batch, batch_err = photos_triage._load_batch_file(entry)
            if batch_err == "batch_not_found":
                if _dir_looks_like_broken_batch(entry):
                    unreadable_batches.append({"batchId": entry.name, "reason": "batch_not_found"})
                continue
            if batch_err is not None or batch is None:
                unreadable_batches.append({"batchId": entry.name, "reason": batch_err or "batch_unreadable"})
                continue

            history = photos_triage._read_history(entry, batch)
            if history is None:
                unreadable_batches.append({"batchId": entry.name, "reason": "decisions_unreadable"})
                continue

            scanned_batches += 1
            source_kind = photos_triage.batch_source_kind(batch)
            prompt_version = _read_batch_prompt_version(entry, batch)
            items_by_id = {str(it["localIdentifier"]): it for it in batch.get("items") or ()}
            batch_id = str(batch["batch_id"])

            for lid, row in history.latest.items():
                item = items_by_id.get(lid)
                if item is None:
                    skipped_ineligible += 1
                    continue
                if bool(item.get("isScreenshot", False)) or item.get("modelAllowed") is not True:
                    skipped_ineligible += 1
                    continue

                key = _case_key(source_kind, lid)
                prev_case = merged_by_key.get(key)
                candidate_rank = (
                    _parse_ts(row.get("decidedAt")),
                    batch_id,
                    str(row.get("decidedAt") or ""),
                )
                if prev_case is not None and candidate_rank <= _decision_rank(prev_case):
                    continue

                preview_name = item.get("previewFilename")
                preview_path = photos_triage._safe_preview_path(entry, preview_name) if isinstance(preview_name, str) and preview_name else None
                preview_bytes: bytes | None = None
                preview_sha: str | None = None
                resolved_preview_name: str | None = preview_name if isinstance(preview_name, str) and preview_name else None

                if preview_path is not None and not preview_path.is_symlink() and preview_path.is_file():
                    try:
                        data = preview_path.read_bytes()
                    except OSError:
                        data = b""
                    if data:
                        preview_bytes = data
                        preview_sha = hashlib.sha256(data).hexdigest()

                if preview_sha is None:
                    # Original batch previews may have been cleaned; reuse archived preview only if same modificationDate.
                    if (
                        prev_case is not None
                        and prev_case.get("modificationDate") == item.get("modificationDate")
                    ):
                        saved_bytes, saved_err = _verify_saved_preview(eval_root, prev_case["previewSha256"])
                        if saved_err is None and saved_bytes is not None:
                            preview_sha = prev_case["previewSha256"]
                            resolved_preview_name = prev_case["previewFilename"]

                if preview_sha is None or not resolved_preview_name:
                    missing_preview_count += 1
                    continue

                if preview_bytes is not None:
                    pending_previews[preview_sha] = preview_bytes

                raw_case = {
                    "caseId": _case_id_for(source_kind, lid),
                    "set": (prev_case or {}).get("set", "exam" if item.get("tripId") in exam_ids else "practice"),
                    "sourceKind": source_kind,
                    "localIdentifier": lid,
                    "modificationDate": item.get("modificationDate"),
                    "suggestedTier": row["suggestedTier"],
                    **{k: row[k] for k in ("shownTier", "toEdit") if k in row},
                    "humanTier": row["humanTier"],
                    "overrideReason": str(row.get("overrideReason") or ""),
                    "promptVersion": prompt_version,
                    "tripId": item.get("tripId") if isinstance(item.get("tripId"), str) else None,
                    "creationDate": item.get("creationDate") if isinstance(item.get("creationDate"), str) else None,
                    "previewFilename": resolved_preview_name,
                    "previewSha256": preview_sha,
                    "batchId": batch_id,
                    "decidedAt": str(row["decidedAt"]),
                    "reviewMode": row["reviewMode"],
                    "suggestedReason": str(row.get("suggestedReason") or ""),
                    "mediaType": str(item.get("mediaType") or "image"),
                    "isLivePhoto": bool(item.get("isLivePhoto", False)),
                    "previewWidth": item.get("previewWidth"),
                    "previewHeight": item.get("previewHeight"),
                    "pixelWidth": item.get("pixelWidth"),
                    "pixelHeight": item.get("pixelHeight"),
                    "durationSec": item.get("durationSec"),
                    "burstIdentifier": item.get("burstIdentifier"),
                    **({"favorite": True} if item.get("favorite") is True else {}),
                    **({"madeAlbum": True} if item.get("madeAlbum") is True else {}),
                    **({"place": item["place"]} if isinstance(item.get("place"), str) and item["place"].strip() else {}),
                }
                validated = _validate_case_record(raw_case)
                if validated is None:
                    skipped_ineligible += 1
                    continue
                merged_by_key[key] = validated

        added_count = 0
        updated_count = 0
        preserved_count = 0
        for key, rec in merged_by_key.items():
            old = existing_by_key.get(key)
            if old is None:
                added_count += 1
            elif old != rec:
                updated_count += 1
            else:
                preserved_count += 1

        final_cases = sorted(
            merged_by_key.values(),
            key=lambda c: (c["sourceKind"], c["localIdentifier"]),
        )
        try:
            _assign_splits(final_cases, exam_trips)
        except ValueError as exc:
            return {"ok": False, "code": "split_conflict", "message": str(exc)}
        cases_sha = stable_json_hash(final_cases)
        cases_doc = {
            "schemaVersion": SCHEMA_VERSION,
            "updatedAt": _now_utc_iso(),
            "casesSha256": cases_sha,
            "cases": final_cases,
        }

        try:
            photos_album_pull.verify_volume_identity(root, vol_identity)
            for sha, data in pending_previews.items():
                dst = _eval_preview_path(eval_root, sha)
                if not dst.exists():
                    _write_private_bytes(dst, data)
                else:
                    saved, serr = _verify_saved_preview(eval_root, sha)
                    if serr is not None or saved is None:
                        _write_private_bytes(dst, data)
            _write_private_json(eval_root / "cases.json", cases_doc)
        except OSError:
            return {
                "ok": False,
                "code": "disk_disconnected",
                "message": "写入对照集时磁盘断开或不可写，已停止。",
            }

        unreadable_count = len(unreadable_batches)
        if unreadable_count > 0:
            msg = (
                f"已更新对照集，共 {len(final_cases)} 条"
                f"（新增 {added_count}、更新 {updated_count}、保留 {preserved_count}），"
                f"另有 {unreadable_count} 个批次读不出已跳过。"
            )
        else:
            msg = (
                f"已更新对照集，共 {len(final_cases)} 条"
                f"（新增 {added_count}、更新 {updated_count}、保留 {preserved_count}）。"
            )
        return {
            "ok": True,
            "code": "ok",
            "cases_file": str(eval_root / "cases.json"),
            "previews_dir": str(previews_dir),
            "cases_sha256": cases_sha,
            "total_count": len(final_cases),
            "added_count": added_count,
            "updated_count": updated_count,
            "preserved_count": preserved_count,
            "skipped_batch_mode_count": 0,
            "skipped_ineligible_count": skipped_ineligible,
            "missing_preview_count": missing_preview_count,
            "scanned_batches": scanned_batches,
            "unreadable_batch_count": unreadable_count,
            "unreadable_batches": unreadable_batches,
            "message": msg,
        }


_PHONE_TIERS = {"cut": footage_tiers.TIER_CUT, "keep": footage_tiers.TIER_MAYBE,
                "good": footage_tiers.TIER_BEST}
_PHONE_TIERS_4 = {
    "cut": photos_triage.TIER4_CUT,
    "cold": photos_triage.TIER4_COLD,
    "fine": photos_triage.TIER4_GOOD,
    "good": photos_triage.TIER4_BEST,
}


def _direct_preview(path, expected):
    from tempfile import TemporaryDirectory
    from intake import photos_folder

    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if expected is not None and digest != expected:
        raise ValueError("原图指纹不符")
    with TemporaryDirectory() as tmp:
        dest = Path(tmp) / "preview.jpg"
        dimensions = photos_folder._render_preview_jpeg(path, dest)
        if not dimensions:
            raise OSError("无法解码")
        return digest, dest.read_bytes(), dimensions[2:]


def collect_direct_cases(sent, judged, decisions, *, media_root=None, shown=None, exam_trips=None):
    root = local_media_root(media_root)
    counts = dict(patched=0, unreadableImage=0, hashMismatch=0, missingImage=0, unmatched=0, unviewed=0, imported=0, stale=0)
    try:
        manifest, results, answers = [json.loads(Path(f).read_text(encoding="utf-8"))
                                      for f in (sent, judged, decisions)]
        display = json.loads(Path(shown).read_text(encoding="utf-8")) if shown else {}
        batches = phone_port.validate_decisions_payload(answers)
        identity, error = photos_album_pull.capture_volume_identity(root)
        if error or identity is None:
            raise OSError("盘不在")
        dest = _ensure_private_dir_chain(root, ".desk-state", "photo-judge-eval")
        _ensure_private_dir_chain(dest, "previews")
        with photos_album_pull.acquire_file_lock(dest / ".eval.lock") as acquired:
            if not acquired:
                return {"ok": False, "code": "busy", "message": "对照集正在使用。"}
            existing, _, err = _load_cases_file(root)
            if err and err != "missing":
                raise ValueError("对照集不可读")
            cases = {_case_key(c["sourceKind"], c["localIdentifier"]): c for c in existing or []}
            exam_ids = {r["tripId"] for r in cases.values() if r.get("set") == "exam"}
            latest = {}
            for batch in batches:
                bid = batch["batchId"]
                if bid not in latest or batch["revision"] > latest[bid]["revision"]:
                    latest[bid] = batch
            for batch in sorted(latest.values(), key=lambda b: b["revision"], reverse=True):
                bid = batch["batchId"]
                mapping = manifest.get(bid, {}).get("map", {})
                items = {it["itemId"]: it for it in batch["items"]}
                batch_is_four = any(it["tier"] in ("fine", "cold") for it in batch["items"])
                counts["unmatched"] += len(set(mapping) ^ set(items))
                for iid in items.keys() & mapping.keys():
                    item = items[iid]
                    name = mapping[iid]
                    path = Path(name)
                    if path.is_absolute() and path.parts[1:2] == ("Volumes",) and not Path(*path.parts[:3]).is_mount():
                        raise OSError("盘不在")
                    if not path.exists():
                        photos_album_pull.verify_volume_identity(root, identity)
                        counts["missingImage"] += 1
                        continue
                    result = results.get(name)
                    if result is None:
                        counts["unmatched"] += 1
                        continue
                    try:
                        digest, data, (width, height) = _direct_preview(path, result.get("sha256") or "")
                    except ValueError:
                        counts["hashMismatch"] += 1
                        continue
                    except OSError:
                        photos_album_pull.verify_volume_identity(root, identity)
                        counts["unreadableImage"] += 1
                        continue
                    lid = photos_triage.FOLDER_ID_PREFIX + digest
                    key = _case_key(photos_triage.SOURCE_KIND_FOLDER, lid)
                    old = cases.get(key)
                    revision = batch["revision"]
                    item_is_four = (
                        batch_is_four
                        or photos_viewing.is_four_tier_version(result.get("ruleVersion"))
                        or result.get("tier") in photos_triage.VALID_FOUR_TIERS
                    )
                    phone_map = _PHONE_TIERS_4 if item_is_four else _PHONE_TIERS
                    shown_tier = display.get(bid, {}).get(iid)
                    if shown_tier:
                        shown_map = _PHONE_TIERS_4 if (shown_tier in ("fine", "cold") or item_is_four) else _PHONE_TIERS
                        shown_tier = shown_map.get(shown_tier, shown_tier)
                        if shown_tier not in photos_triage.ALL_VALID_TIERS:
                            raise ValueError("实发档无效")
                    if (old and bid == old["batchId"] and revision == old.get("directRevision")
                            and shown_tier and "shownTier" not in old):
                        old["shownTier"] = shown_tier
                        counts["patched"] += 1
                        continue
                    if old and (bid != old["batchId"] or revision <= old.get("directRevision", revision)):
                        counts["stale"] += 1
                        continue
                    if item["tier"] not in phone_map:
                        raise ValueError("人工档无效")
                    sha = hashlib.sha256(data).hexdigest()
                    tier = result["tier"]
                    row = _validate_case_record({
                        "sourceKind": key[0], "localIdentifier": lid, "originalSha256": digest,
                        "humanTier": phone_map[item["tier"]], "overrideReason": item["reason"] or "",
                        "suggestedTier": phone_map.get(tier, tier), "promptVersion": result["ruleVersion"],
                        "set": (old or {}).get("set", "exam" if bid in exam_ids else "practice"),
                        "batchId": bid, "tripId": bid, "directRevision": revision, "toEdit": item["toEdit"],
                        **({"shownTier": shown_tier} if shown_tier else {}),
                        "previewSha256": sha, "previewFilename": sha + ".jpg", "reviewMode": item["reviewed"],
                        "previewWidth": width, "previewHeight": height, "decidedAt": _now_utc_iso(),
                    })
                    if row is None:
                        raise ValueError("判断结果字段无效")
                    _write_private_bytes(_eval_preview_path(dest, sha), data)
                    cases[key] = row
                    counts["imported"] += 1
                    if item["reviewed"] == "batch":
                        counts["unviewed"] += 1
            rows = [cases[k] for k in sorted(cases)]
            _assign_splits(rows, exam_trips)
            photos_album_pull.verify_volume_identity(root, identity)
            if counts["imported"] or counts["patched"] or exam_trips is not None:
                _write_private_json(dest / "cases.json", {
                    "schemaVersion": SCHEMA_VERSION, "updatedAt": _now_utc_iso(),
                    "casesSha256": stable_json_hash(rows), "cases": rows})
            skipped = sum(counts[k] for k in ("missingImage", "unmatched", "stale", "hashMismatch", "unreadableImage"))
            return {"ok": True, **counts, "skipped": skipped, "message": (
                f"收进 {counts['imported']} 张（其中默认认可 {counts['unviewed']} 张），跳过 {skipped} 张，补上 {counts['patched']} 张实发档，"
                "缺图 {missingImage} 张，编号或结果不符 {unmatched} 条，"
                "打不开 {unreadableImage} 张，指纹不符 {hashMismatch} 张，旧版或重复 {stale} 张。".format(**counts))}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, DeskUnreadable) as exc:
        return {"ok": False, "code": "direct_invalid", "message": str(exc), **counts, "imported": 0, "unviewed": 0}


def _validate_version_name(version: JsonValue) -> str | None:
    if not isinstance(version, str) or not _VERSION_SAFE_RE.fullmatch(version):
        return None
    if photos_viewing._required_keys_for_version(version) is None:
        return None
    return version


def _is_best_tier(tier: JsonValue) -> bool:
    return tier in (footage_tiers.TIER_BEST, photos_triage.TIER4_BEST)


def _is_cut_tier(tier: JsonValue) -> bool:
    return tier in (footage_tiers.TIER_CUT, photos_triage.TIER4_CUT)


def _is_middle_tier(tier: JsonValue) -> bool:
    return tier in (footage_tiers.TIER_MAYBE, photos_triage.TIER4_GOOD, photos_triage.TIER4_COLD)


def _is_converted_three_tier(human: JsonValue, predicted: JsonValue) -> bool:
    return human in photos_triage.VALID_TIERS and predicted in photos_triage.VALID_FOUR_TIERS


def _tiers_match(human: JsonValue, predicted: JsonValue) -> bool:
    if human not in photos_triage.ALL_VALID_TIERS or predicted not in photos_triage.ALL_VALID_TIERS:
        return False
    if (human in photos_triage.VALID_FOUR_TIERS) == (predicted in photos_triage.VALID_FOUR_TIERS):
        return human == predicted
    return (
        (_is_best_tier(human) and _is_best_tier(predicted))
        or (_is_cut_tier(human) and _is_cut_tier(predicted))
        or (_is_middle_tier(human) and _is_middle_tier(predicted))
    )


def _compute_metrics(case_results: Sequence[Mapping[str, JsonValue]]) -> JsonRecord:
    total_cases = len(case_results)
    effective_count = 0
    missing_result_count = 0
    matched_count = 0
    converted_3tier_count = 0
    predicted_cut_count = 0
    cut_fp_count = 0
    missed_cut_count = 0
    human_cut_count = 0
    best_matched_count = 0
    best_over_predicted_count = 0
    human_best_count = 0
    predicted_best_count = 0

    for row in case_results:
        human = row["humanTier"]
        predicted = row.get("predictedTier")
        if row.get("modelResultMissing") or predicted not in photos_triage.ALL_VALID_TIERS:
            missing_result_count += 1
            continue
        effective_count += 1
        if _is_converted_three_tier(human, predicted):
            converted_3tier_count += 1
        if _tiers_match(human, predicted):
            matched_count += 1
        if _is_cut_tier(human):
            human_cut_count += 1
            if not _is_cut_tier(predicted):
                missed_cut_count += 1
        if _is_cut_tier(predicted):
            predicted_cut_count += 1
            if not _is_cut_tier(human):
                cut_fp_count += 1
        if _is_best_tier(human):
            human_best_count += 1
            if _is_best_tier(predicted):
                best_matched_count += 1
        if _is_best_tier(predicted):
            predicted_best_count += 1
            if not _is_best_tier(human):
                best_over_predicted_count += 1

    if effective_count > 0:
        match_rate: float | None = round(matched_count / effective_count, 6)
        match_rate_label = f"{(matched_count / effective_count) * 100:.2f}%"
    else:
        match_rate = None
        match_rate_label = NO_SAMPLE_LABEL

    if predicted_cut_count > 0:
        cut_fp_rate: float | None = round(cut_fp_count / predicted_cut_count, 6)
        cut_fp_rate_label = f"{(cut_fp_count / predicted_cut_count) * 100:.2f}%"
        cut_fp_over_2pct = (
            cut_fp_count * CUT_FP_WARN_DENOMINATOR > predicted_cut_count * CUT_FP_WARN_NUMERATOR
        )
    else:
        cut_fp_rate = None
        cut_fp_rate_label = NO_SAMPLE_LABEL
        cut_fp_over_2pct = False

    return {
        "totalCases": total_cases,
        "effectiveCount": effective_count,
        "missingResultCount": missing_result_count,
        "matchedCount": matched_count,
        "convertedThreeTierCount": converted_3tier_count,
        "matchRate": match_rate,
        "matchRateLabel": match_rate_label,
        "predictedCutCount": predicted_cut_count,
        "cutFalsePositiveCount": cut_fp_count,
        "cutFalsePositiveRate": cut_fp_rate,
        "cutFalsePositiveRateLabel": cut_fp_rate_label,
        "cutFalsePositiveOver2Pct": cut_fp_over_2pct,
        "humanCutCount": human_cut_count,
        "missedCutCount": missed_cut_count,
        "humanBestCount": human_best_count,
        "predictedBestCount": predicted_best_count,
        "bestMatchedCount": best_matched_count,
        "bestPrecision": best_matched_count / predicted_best_count if predicted_best_count else None,
        "bestRecall": best_matched_count / human_best_count if human_best_count else None,
        "bestPrecisionLabel": f"{best_matched_count / predicted_best_count:.2%}" if predicted_best_count else "样本不足",
        "bestRecallLabel": f"{best_matched_count / human_best_count:.2%}" if human_best_count else "样本不足",
        "bestOverPredictedCount": best_over_predicted_count,
    }


def _restore_origins(batch, cases):
    by_id = {case["caseId"]: case for case in cases}
    trips = {}
    for item in batch["items"]:
        case = by_id[item["localIdentifier"]]
        item["sourceKind"] = case["sourceKind"]
        trip = case.get("tripId") or "trip-undated"
        item["tripId"] = trip
        group = trips.setdefault(trip, {"trip_id": trip, "kind": "undated", "asset_ids": [],
                                       "captured_at_start": None, "captured_at_end": None})
        group["asset_ids"].append(case["caseId"])
        date = case.get("creationDate")
        if date:
            group["kind"] = "trip"
            group["captured_at_start"] = min(group["captured_at_start"] or date, date)
            group["captured_at_end"] = max(group["captured_at_end"] or date, date)
    batch["trips"] = list(trips.values())
    sources = {c["sourceKind"] for c in cases}
    # The desk owns synthetic previews only. Folder batches trigger real-original verification.
    batch["sourceKinds"] = sorted(sources)


def _build_eval_desk_batch(
    *,
    desk_root: Path,
    eval_root: Path,
    batch_id: str,
    cases: Sequence[Mapping[str, JsonValue]],
) -> tuple[Path, list[JsonRecord]]:
    batch_dir = _ensure_private_dir_chain(desk_root, ".desk-state", "photos-triage", batch_id)
    now_iso = _now_utc_iso()

    raw_items: list[dict[str, Any]] = []
    dates: list[str] = []
    for idx, case in enumerate(cases, start=1):
        preview_bytes, perr = _verify_saved_preview(eval_root, case["previewSha256"])
        if perr is not None or preview_bytes is None:
            raise FileNotFoundError(perr or "preview_missing")
        preview_filename = f"preview_{idx:04d}.jpg"
        preview_dst = batch_dir / preview_filename
        _write_private_bytes(preview_dst, preview_bytes)

        pw, ph = photos_triage._probe_image_dimensions(preview_dst)
        if pw is None:
            pw = case.get("previewWidth")
        if ph is None:
            ph = case.get("previewHeight")

        cdate = case.get("creationDate")
        if isinstance(cdate, str) and cdate:
            dates.append(cdate)

        raw_items.append({
            "localIdentifier": case["caseId"],
            "creationDate": cdate,
            "modificationDate": case.get("modificationDate"),
            "mediaType": case.get("mediaType") or "image",
            "isLivePhoto": bool(case.get("isLivePhoto", False)),
            "isScreenshot": False,
            "albumsReadable": True,
            "albums": [],
            "inExcludedAlbum": False,
            "hasLocation": False,
            "latitude": None,
            "longitude": None,
            **({"place": case["place"]} if isinstance(case.get("place"), str) and case["place"].strip() else {}),
            **({"favorite": True} if case.get("favorite") is True else {}),
            **({"madeAlbum": True} if case.get("madeAlbum") is True else {}),
            "pixelWidth": case.get("pixelWidth") or pw,
            "pixelHeight": case.get("pixelHeight") or ph,
            "previewWidth": pw,
            "previewHeight": ph,
            "durationSec": case.get("durationSec"),
            "burstIdentifier": case.get("burstIdentifier"),
            "ok": True,
            "code": "ok",
            "message": "",
            "previewFilename": preview_filename,
        })

    since_iso = min(dates) if dates else now_iso
    until_iso = max(dates) if dates else now_iso
    raw_doc = {
        "schema_version": photos_triage.BATCH_SCHEMA_VERSION,
        "batch_id": batch_id,
        "created_at": now_iso,
        "items": raw_items,
    }
    _write_private_json(batch_dir / "raw-items.json", raw_doc)

    batch_payload, _ = photos_triage._build_batch_payload(
        batch_id=batch_id,
        created_at=now_iso,
        since_iso=since_iso,
        until_iso=until_iso,
        limit=len(raw_items),
        exclude_albums=[],
        excluded_count=0,
        valid_raw_items=raw_items,
        batch_dir=batch_dir,
        model_opinions=None,
        model_name=None,
        source_kind=photos_triage.SOURCE_KIND_ICLOUD,
    )
    _restore_origins(batch_payload, cases)
    _write_private_json(batch_dir / "batch.json", batch_payload)

    # Sanity verify the generated batch passes the real loaders.
    loaded_batch, b_err = photos_triage._load_batch_file(batch_dir)
    loaded_raw, r_err = photos_triage._load_raw_items_file(batch_dir)
    if b_err is not None or loaded_batch is None or r_err is not None or loaded_raw is None:
        raise ValueError("eval_batch_invalid")
    return batch_dir, raw_items


def _load_run_results(root: Path, version: str, attempt=None, *, slot=None) -> tuple[JsonRecord | None, str | None]:
    if not isinstance(version, str) or not _VERSION_SAFE_RE.fullmatch(version):
        return None, "invalid_version"
    parts = ("runs", version) if attempt is None else ("attempts", version, str(attempt))
    parent = _eval_root(root).joinpath(*parts[:-1])
    if slot is None:
        current, err = _read_json_strict(parent / f".{parts[-1]}.current.json")
        if err != "missing":
            if err or not isinstance(current, dict):
                return None, "eval_run_unreadable"
            slot = current.get("slot")
            if not isinstance(slot, str) or not re.fullmatch(re.escape(parts[-1]) + r"(?:-[0-9a-f]{64})?", slot):
                return None, "eval_run_unreadable"
    if slot:
        parts = (*parts[:-1], slot)
    parent_state = _check_parent_dirs_readable(root, ".desk-state", "photo-judge-eval", *parts)
    if parent_state == "missing":
        return None, "run_not_found"
    if parent_state is not None:
        return None, "eval_run_unreadable"
    run_dir = _eval_root(root).joinpath(*parts)
    doc, err = _read_json_strict(run_dir / "results.json")
    if err == "missing":
        return None, "run_not_found"
    if err is not None or not isinstance(doc, dict):
        return None, "eval_run_unreadable"
    if (
        type(doc.get("schemaVersion")) is not int
        or doc["schemaVersion"] != SCHEMA_VERSION
        or doc.get("version") != version
        or not isinstance(doc.get("casesSha256"), str)
        or not isinstance(doc.get("rulesSha256"), str)
        or not isinstance(doc.get("promptSha256"), str)
        or not isinstance(doc.get("metrics"), dict)
        or not isinstance(doc.get("items"), list)
    ):
        return None, "eval_run_unreadable"
    # Verify rules snapshot file consistency when present (or reject if corrupt/symlink).
    rules_doc, r_err = _read_json_strict(run_dir / "rules.json")
    if r_err is not None or not isinstance(rules_doc, dict):
        return None, "eval_run_unreadable"
    try:
        validated_rules = phone_port.validate_rules_payload({"rules": rules_doc.get("rules")})
    except DeskUnreadable:
        return None, "eval_run_unreadable"
    if rules_doc.get("rulesSha256") != stable_json_hash(validated_rules) or rules_doc.get("rulesSha256") != doc["rulesSha256"]:
        return None, "eval_run_unreadable"
    return doc, None


def _read_roster(root, roster):
    entries = json.loads(Path(roster).read_text(encoding="utf-8"))
    dest = _ensure_private_dir_chain(root, ".desk-state", "photo-judge-eval")
    _ensure_private_dir_chain(dest, "previews")
    rows = []
    seen = set()
    for entry in entries:
        path = Path(entry["path"])
        digest, data, (width, height) = _direct_preview(path, entry.get("sha256"))
        if digest in seen:
            raise ValueError("名单有重复图")
        seen.add(digest)
        sha = hashlib.sha256(data).hexdigest()
        _write_private_bytes(_eval_preview_path(dest, sha), data)
        rows.append({"caseId": _case_id_for(entry["source"], digest), "localIdentifier": digest,
                     "sourceKind": entry["source"], "tripId": entry["group"], "humanTier": None,
                     "suggestedTier": None, "previewSha256": sha, "previewWidth": width,
                     "previewHeight": height, "creationDate": None, "modificationDate": None})
    return rows, stable_json_hash(rows), None


def run_stability(version, *, times=3, seed=42, **options):
    from itertools import combinations
    from statistics import median

    if type(times) is not int or times < 2:
        return {"ok": False, "code": "invalid_times", "message": "至少需要两次。"}
    files = []
    predictions = []
    for attempt in range(1, times + 1):
        result = run_version(version, attempt=attempt, seed=seed, **options)
        if not result["ok"]:
            return {**result, "attempt": attempt}
        path = Path(result["results_file"])
        doc, err = _read_json_strict(path)
        if err or not isinstance(doc, dict):
            return {"ok": False, "code": "unreadable", "message": "本次结果读不到。"}
        signature = tuple(doc[k] for k in ("casesSha256", "rulesSha256", "promptSha256", "seed"))
        if files and signature != first:
            return {"ok": False, "code": "inputs_changed", "message": "各次输入不一致。"}
        first = signature
        if not files and options.get("rules") is None:
            frozen, err = _read_json_strict(path.parent / "rules.json")
            if err or not isinstance(frozen, dict) or not isinstance(frozen.get("rules"), list):
                return {"ok": False, "code": "rules_invalid", "message": "首轮判法快照读不到。"}
            options["rules"] = frozen["rules"]
        files.append(str(path))
        predictions.append({r["caseId"]: r["predictedTier"] for r in doc["items"]})
    if not predictions[0] or any(p.keys() != predictions[0].keys() or None in p.values() for p in predictions):
        return {"ok": False, "code": "missing_result", "message": "各次结果不齐。"}
    agreement = sum(len({p[k] for p in predictions}) == 1 for k in predictions[0]) / len(predictions[0])
    best = [{k for k, v in p.items() if _is_best_tier(v)} for p in predictions]
    overlaps = [len(a & b) / len(a | b) for a, b in combinations(best, 2) if a or b]
    low = min(overlaps) if overlaps else "样本不足"
    mid = median(overlaps) if overlaps else "样本不足"
    tier_label = "四档一致" if photos_viewing.is_four_tier_version(version) else "三档一致"
    return {"ok": True, "seed": seed, "files": files, "agreement": agreement,
            "bestOverlapMin": low, "bestOverlapMedian": mid,
            "message": f"{tier_label} {agreement:.2%}，特别好重合度最低 {low}，中位数 {mid}，种子 {seed}。"}


def _reason_overlap(reason, text):
    a, b = ("".join(c for c in v if c.isalnum()) for v in (reason, text))
    if not a or not b:
        return False
    if min(len(a), len(b)) < 4:
        return a == b
    return a in b or b in a


def run_version(
    version: str,
    *,
    media_root: str | Path | None = None,
    rules: Sequence[Mapping[str, JsonValue]] | None = None,
    rules_port: phone_port.PhonePort | None = None,
    desk_command: Sequence[str] | str | Path | None = None,
    cli_command: Sequence[str] | None = None,
    real_home: str | Path | None = None,
    temp_root: str | Path | None = None,
    timeout_sec: float | None = None,
    rng: random.Random | None = None,
    rerun: bool = False,
    attempt: int | None = None,
    seed: int = 42,
    roster: Path | str | None = None,
) -> JsonRecord:
    """Evaluate a prompt version on the collected reference set using view_batch + apply_opinions."""
    if attempt is not None and (type(attempt) is not int or attempt < 1):
        return {"ok": False, "code": "invalid_attempt", "message": "次数编号应为正整数。"}
    if roster and attempt is None:
        return {"ok": False, "code": "attempt_required", "message": "外部名单需指定次数编号。"}
    valid_version = _validate_version_name(version)
    if valid_version is None:
        return {
            "ok": False,
            "code": "invalid_version",
            "message": f"不认识的判图说明版本：{version}。",
        }

    try:
        prompt_text = photos_viewing._read_judge_prompt(valid_version)
    except (OSError, ValueError):
        return {
            "ok": False,
            "code": "judge_prompt_unreadable",
            "message": f"判图说明 {valid_version} 读不到或内容为空。",
        }
    prompt_sha = hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()

    explicit_rules: list[dict[str, str]] | None = None
    explicit_rules_sha: str | None = None
    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        return {
            "ok": False,
            "code": "disk_disconnected",
            "message": "素材盘未挂载或已断开，无法评测。",
        }

    try:
        cases, cases_sha, cases_err = _read_roster(root, roster) if roster else _load_cases_file(root)
    except (OSError, TypeError, KeyError, ValueError, AttributeError) as exc:
        return {"ok": False, "code": "invalid_roster", "message": str(exc)}
    snapshot_sha = cases_sha
    exams = []
    if cases:
        try:
            _check_splits(cases)
        except ValueError as exc:
            return {"ok": False, "code": "split_conflict", "message": str(exc)}
        exams = [r for r in cases if r.get("set") == "exam"]
        if exams:
            cases = exams
            if rules is None:
                return {"ok": False, "code": "exam_rules_required", "message": "考试需要明确传入冻结判法。"}
    if rules is not None:
        if not isinstance(rules, (list, tuple)) or any(not isinstance(r, Mapping) for r in rules):
            return {"ok": False, "code": "rules_invalid", "message": "判法格式无效。"}
        if exams:
            forbidden = {r[k] for r in exams for k in ("caseId", "localIdentifier", "tripId", "previewSha256")}
            forbidden.discard(None)
            reasons = {r["overrideReason"].strip() for r in exams if r["overrideReason"].strip()}
            fields = ("caseId", "localIdentifier", "tripId", "previewSha256")
            leaked = [i for i, rule in enumerate(rules, 1)
                      if any(str(rule.get(k)) in forbidden for k in fields)
                      or any(_reason_overlap(reason, str(rule.get("text", ""))) for reason in reasons)]
            if leaked:
                return {"ok": False, "code": "exam_leak", "leakCount": len(leaked), "ruleNumbers": leaked,
                        "message": f"发现 {len(leaked)} 条考试来源判法，第 { '、'.join(map(str, leaked)) } 条。"}
        try:
            explicit_rules = phone_port.validate_rules_payload({
                "rules": [{k: v for k, v in r.items() if k not in ("caseId", "localIdentifier", "tripId", "previewSha256")}
                          for r in rules]})
        except DeskUnreadable:
            return {"ok": False, "code": "rules_invalid", "message": "判法格式无效。"}
        explicit_rules_sha = stable_json_hash(explicit_rules)
    if cases and attempt is not None:
        random.Random(seed).shuffle(cases)
        cases_sha = stable_json_hash([seed, cases])
        rng = random.Random(seed)
    if cases_err == "missing":
        return {
            "ok": False,
            "code": "cases_missing",
            "message": "还没有对照集，请先运行 collect 收集对照集。",
        }
    if cases_err is not None or cases is None or cases_sha is None:
        return {
            "ok": False,
            "code": "cases_unreadable",
            "message": "对照集文件损坏或不可读，无法评测。",
        }
    if not cases:
        return {
            "ok": False,
            "code": "cases_empty",
            "message": "对照集为空，无法评测。",
        }

    eval_root = _eval_root(root)
    for case in cases:
        _, perr = _verify_saved_preview(eval_root, case["previewSha256"])
        if perr is not None:
            return {
                "ok": False,
                "code": perr,
                "message": "对照集有缺失或损坏的小图，无法评测。",
            }

    try:
        eval_root = _ensure_private_dir_chain(root, ".desk-state", "photo-judge-eval")
        if attempt is None:
            runs_dir = _ensure_private_dir_chain(eval_root, "runs")
            slot = valid_version
        else:
            runs_dir = _ensure_private_dir_chain(eval_root, "attempts", valid_version)
            slot = str(attempt)
    except OSError:
        return {
            "ok": False,
            "code": "eval_dir_unwritable",
            "message": "评测目录不可写或存在非法链接，已停止。",
        }

    lock_path = eval_root / ".eval.lock"
    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
        if not acquired:
            return {
                "ok": False,
                "code": "busy",
                "message": "评测目录正被另一个操作占用，请稍后再试。",
            }

        if not roster:
            _, latest_sha, latest_err = _load_cases_file(root)
            if latest_err or latest_sha != snapshot_sha:
                return {"ok": False, "code": "cases_changed", "message": "等待期间对照集已变化，请重新评测。"}
        primary = runs_dir / slot
        pointer = runs_dir / f".{slot}.current.json"
        change = None
        if primary.exists() and not primary.is_symlink():
            if rerun and explicit_rules is None:
                explicit_rules, rules_err = photos_viewing._fetch_viewing_rules(
                    root, rules_port=rules_port, desk_command=desk_command)
                if rules_err or explicit_rules is None:
                    return {"ok": False, "code": rules_err or "rules_unavailable", "message": "读取判法失败。"}
                explicit_rules_sha = stable_json_hash(explicit_rules)
            previous, err = _read_json_strict(primary / "meta.json")
            if err or not isinstance(previous, dict):
                return {"ok": False, "code": "eval_run_unreadable", "message": "原留档不可读。"}
            if not all(isinstance(previous.get(k), str) for k in ("casesSha256", "rulesSha256", "promptSha256")):
                return {"ok": False, "code": "eval_run_unreadable", "message": "原留档缺输入指纹。"}
            if previous["casesSha256"] != cases_sha:
                change = "cases_changed"
            elif previous["promptSha256"] != prompt_sha:
                change = "prompt_changed"
            elif explicit_rules_sha and explicit_rules_sha != previous["rulesSha256"]:
                change = "rules_changed"
            if change:
                if explicit_rules is None:
                    snapshot, err = _read_json_strict(primary / "rules.json")
                    if err or not isinstance(snapshot, dict) or not isinstance(snapshot.get("rules"), list):
                        return {"ok": False, "code": "rules_invalid", "message": "原留档规则不可读。"}
                    explicit_rules = snapshot["rules"]
                    explicit_rules_sha = stable_json_hash(explicit_rules)
                    if explicit_rules_sha != previous["rulesSha256"]:
                        return {"ok": False, "code": "rules_invalid", "message": "原留档规则指纹不符。"}
                fingerprint = stable_json_hash([cases_sha, prompt_sha, explicit_rules_sha, seed])
                slot = f"{slot}-{fingerprint}"
        run_dir = runs_dir / slot
        eval_batch_id = f"eval-{valid_version.replace('.', '_')}"
        meta_path = run_dir / "meta.json"
        rules_path = run_dir / "rules.json"
        results_path = run_dir / "results.json"
        desk_root = run_dir / "desk"

        can_resume = False
        restarted_reason: str | None = change
        frozen_rules: list[dict[str, str]] | None = None
        frozen_rules_sha: str | None = None

        if run_dir.is_symlink():
            return {
                "ok": False,
                "code": "eval_run_unreadable",
                "message": f"评测目录 {valid_version} 是非法符号链接，已停止。",
            }

        if run_dir.exists() and not rerun:
            existing_results, res_err = _load_run_results(root, valid_version, attempt, slot=slot)
            if res_err is None and existing_results is not None:
                same_cases = existing_results["casesSha256"] == cases_sha
                same_prompt = existing_results["promptSha256"] == prompt_sha
                same_rules = explicit_rules_sha is None or existing_results["rulesSha256"] == explicit_rules_sha
                if same_cases and same_prompt and same_rules:
                    _write_private_json(pointer, {"slot": slot})
                    m = existing_results["metrics"]
                    return {
                        "ok": True,
                        "code": "ok",
                        "version": valid_version,
                        "reused": True,
                        "resumed": False,
                        "cases_sha256": cases_sha,
                        "rules_sha256": existing_results["rulesSha256"],
                        "results_file": str(results_path),
                        "metrics": m,
                        "message": _format_run_message(valid_version, m, reused=True),
                    }
                restarted_reason = "cases_changed" if not same_cases else ("prompt_changed" if not same_prompt else "rules_changed")
            elif res_err == "run_not_found":
                # Possibly an interrupted run with meta.json + rules.json + desk progress.
                meta_doc, m_err = _read_json_strict(meta_path)
                rules_doc, r_err = _read_json_strict(rules_path)
                if m_err is not None or r_err is not None or not isinstance(meta_doc, dict) or not isinstance(rules_doc, dict):
                    return {
                        "ok": False,
                        "code": "eval_run_unreadable",
                        "message": f"版本 {valid_version} 的评测记录损坏，请加 --rerun 重新评测。",
                    }
                try:
                    saved_rules = phone_port.validate_rules_payload({"rules": rules_doc.get("rules")})
                except DeskUnreadable:
                    return {
                        "ok": False,
                        "code": "eval_run_unreadable",
                        "message": f"版本 {valid_version} 的规则快照损坏，请加 --rerun 重新评测。",
                    }
                saved_rules_sha = stable_json_hash(saved_rules)
                if rules_doc.get("rulesSha256") != saved_rules_sha or meta_doc.get("rulesSha256") != saved_rules_sha:
                    return {
                        "ok": False,
                        "code": "eval_run_unreadable",
                        "message": f"版本 {valid_version} 的规则快照校验不一致，请加 --rerun 重新评测。",
                    }
                same_cases = meta_doc.get("casesSha256") == cases_sha
                same_prompt = meta_doc.get("promptSha256") == prompt_sha
                same_rules = explicit_rules_sha is None or saved_rules_sha == explicit_rules_sha
                if same_cases and same_prompt and same_rules:
                    can_resume = True
                    frozen_rules = saved_rules
                    frozen_rules_sha = saved_rules_sha
                else:
                    restarted_reason = "cases_changed" if not same_cases else ("prompt_changed" if not same_prompt else "rules_changed")
            else:
                return {
                    "ok": False,
                    "code": "eval_run_unreadable",
                    "message": f"版本 {valid_version} 的评测结果损坏，请加 --rerun 重新评测。",
                }

        if not can_resume:
            if explicit_rules is not None and explicit_rules_sha is not None:
                frozen_rules = explicit_rules
                frozen_rules_sha = explicit_rules_sha
            else:
                fetched_rules, rules_err = photos_viewing._fetch_viewing_rules(
                    root, rules_port=rules_port, desk_command=desk_command,
                )
                if rules_err is not None or fetched_rules is None:
                    return {
                        "ok": False,
                        "code": rules_err or "rules_unavailable",
                        "message": f"获取用户判法失败（{rules_err or 'rules_unavailable'}），已停止评测。",
                    }
                frozen_rules = fetched_rules
                frozen_rules_sha = stable_json_hash(frozen_rules)

            if run_dir.exists():
                if not rerun:
                    return {"ok": False, "code": "inputs_changed", "message": "留档不匹配，保留原目录。"}
                shutil.rmtree(run_dir)
            try:
                _ensure_private_dir_chain(runs_dir, slot)
                _ensure_private_dir_chain(run_dir, "desk")
                _build_eval_desk_batch(
                    desk_root=desk_root,
                    eval_root=eval_root,
                    batch_id=eval_batch_id,
                    cases=cases,
                )
                rules_doc = {
                    "schemaVersion": SCHEMA_VERSION,
                    "rulesSha256": frozen_rules_sha,
                    "rules": frozen_rules,
                }
                meta_doc = {
                    "schemaVersion": SCHEMA_VERSION,
                    "version": valid_version,
                    "promptSha256": prompt_sha,
                    "casesSha256": cases_sha,
                    "caseCount": len(cases),
                    "rulesSha256": frozen_rules_sha,
                    "batchId": eval_batch_id,
                    "status": "in_progress",
                    "startedAt": _now_utc_iso(),
                }
                _write_private_json(rules_path, rules_doc)
                _write_private_json(meta_path, meta_doc)
            except (OSError, ValueError) as exc:
                return {
                    "ok": False,
                    "code": "eval_setup_failed",
                    "message": f"准备评测批次失败：{exc}。",
                }

        assert frozen_rules is not None and frozen_rules_sha is not None
        eval_batch_dir = desk_root / ".desk-state" / "photos-triage" / eval_batch_id
        viewing_dir = eval_batch_dir / "viewing"
        opinions_path = viewing_dir / "opinions.json"
        progress_path = viewing_dir / "progress.json"

        # If view_batch already finished in a prior attempt (opinions.json written and progress cleared),
        # skip straight to apply_opinions; otherwise invoke photos_viewing.view_batch (which resumes progress).
        viewing_already_done = False
        if can_resume and opinions_path.is_file() and not progress_path.exists():
            saved_ops, op_err = photos_triage._load_model_opinions_file(opinions_path)
            if op_err is None and saved_ops is not None:
                try:
                    pv, psha, rsha = photos_triage._judge_metadata(eval_batch_dir, saved_ops)
                    if pv == valid_version and psha == prompt_sha and rsha == frozen_rules_sha:
                        viewing_already_done = True
                except ValueError:
                    viewing_already_done = False

        if not viewing_already_done:
            view_res = photos_viewing.view_batch(
                eval_batch_id,
                media_root=desk_root,
                timeout_sec=timeout_sec,
                cli_command=cli_command,
                real_home=real_home,
                temp_root=temp_root,
                rng=rng,
                prompt_version=valid_version,
                rules=frozen_rules,
            )
            if not view_res.get("ok"):
                return {
                    "ok": False,
                    "code": str(view_res.get("code") or "view_failed"),
                    "version": valid_version,
                    "resumed": can_resume,
                    "resumable": progress_path.is_file(),
                    "chunks_completed": int(view_res.get("chunks_completed") or 0),
                    "chunks_total": view_res.get("chunks_total"),
                    "message": str(view_res.get("message") or f"版本 {valid_version} 评测中断，下次再跑可接着原进度。"),
                }

        apply_res = photos_triage.apply_opinions(
            eval_batch_id,
            media_root=desk_root,
        )
        if not apply_res.get("ok"):
            return {
                "ok": False,
                "code": str(apply_res.get("code") or "apply_opinions_failed"),
                "version": valid_version,
                "message": str(apply_res.get("message") or f"版本 {valid_version} 并入判图结果失败。"),
            }

        final_batch, b_err = photos_triage._load_batch_file(eval_batch_dir)
        opinions, op_err = photos_triage._load_model_opinions_file(opinions_path)
        if b_err is not None or final_batch is None or op_err is not None or opinions is None:
            return {
                "ok": False,
                "code": "eval_result_unreadable",
                "version": valid_version,
                "message": f"版本 {valid_version} 评测结果文件读取失败。",
            }

        _restore_origins(final_batch, cases)
        _write_private_json(eval_batch_dir / "batch.json", final_batch)
        final_items_by_id = {str(it["localIdentifier"]): it for it in final_batch["items"]}
        case_results: list[dict[str, Any]] = []
        for case in cases:
            cid = case["caseId"]
            raw_op = opinions.get(cid)
            final_it = final_items_by_id.get(cid)
            has_model_result = (
                isinstance(raw_op, Mapping)
                and raw_op.get("tier") in photos_triage.ALL_VALID_TIERS
                and isinstance(final_it, Mapping)
                and final_it.get("suggestedTier") in photos_triage.ALL_VALID_TIERS
            )
            predicted_tier = str(final_it["suggestedTier"]) if has_model_result and final_it is not None else None
            case_results.append({
                "caseId": cid,
                "tripId": case.get("tripId"),
                "set": case.get("set", "practice"),
                "sourceKind": case["sourceKind"],
                "localIdentifier": case["localIdentifier"],
                "reviewMode": case.get("reviewMode"),
                "humanTier": case["humanTier"],
                "originalSuggestedTier": case["suggestedTier"],
                "predictedTier": predicted_tier,
                "modelResultMissing": not has_model_result,
                "matched": bool(has_model_result and _tiers_match(case["humanTier"], predicted_tier)),
                "convertedFromThreeTier": bool(has_model_result and _is_converted_three_tier(case["humanTier"], predicted_tier)),
                "flaw": str(final_it.get("flaw") or "") if isinstance(final_it, Mapping) else "",
                "reasonCode": str(final_it.get("reasonCode") or "") if isinstance(final_it, Mapping) else "",
                "detail": str(final_it.get("detail") or "") if isinstance(final_it, Mapping) else "",
            })

        metrics = _review_metrics([r for r in case_results if r["humanTier"] is not None])
        finished_at = _now_utc_iso()
        results_doc = {
            **({"attempt": attempt, "seed": seed} if attempt is not None else {}),
            "schemaVersion": SCHEMA_VERSION,
            "version": valid_version,
            "promptSha256": prompt_sha,
            "casesSha256": cases_sha,
            "rulesSha256": frozen_rules_sha,
            "batchId": eval_batch_id,
            "finishedAt": finished_at,
            "metrics": metrics,
            "items": case_results,
        }
        try:
            photos_album_pull.verify_volume_identity(root, vol_identity)
            _write_private_json(results_path, results_doc)
            _write_private_json(pointer, {"slot": slot})
            meta_update, _ = _read_json_strict(meta_path)
            if isinstance(meta_update, dict):
                meta_update["status"] = "completed"
                meta_update["finishedAt"] = finished_at
                _write_private_json(meta_path, meta_update)
        except OSError:
            return {
                "ok": False,
                "code": "disk_disconnected",
                "version": valid_version,
                "message": "保存评测结果时磁盘断开或不可写。",
            }

        out: dict[str, Any] = {
            "ok": True,
            "code": "ok",
            "version": valid_version,
            "reused": False,
            "resumed": can_resume,
            "cases_sha256": cases_sha,
            "rules_sha256": frozen_rules_sha,
            "results_file": str(results_path),
            "metrics": metrics,
            "message": _format_run_message(valid_version, metrics, reused=False),
        }
        if restarted_reason is not None:
            out["restarted_reason"] = restarted_reason
        return out


def _review_metrics(rows):
    metrics = _compute_metrics(rows)
    if all(row.get("reviewMode") in ("viewed", "batch") for row in rows):
        viewed = [row for row in rows if row["reviewMode"] == "viewed"]
        metrics.update(viewedCount=len(viewed), batchCount=len(rows) - len(viewed),
                       viewedMetrics=_compute_metrics(viewed))
    return metrics


def _review_summary(metrics):
    viewed = metrics.get("viewedMetrics")
    if not isinstance(viewed, dict) or any(metrics.get(k) is None for k in ("viewedCount", "batchCount")):
        return "逐张看过和默认认可的张数及分项成绩读不到"
    return (f"逐张看过 {metrics['viewedCount']} 张，没改动、默认认可 {metrics['batchCount']} 张，"
            f"只算逐张看过的对上 {viewed['matchedCount']}/{viewed['effectiveCount']}（{viewed['matchRateLabel']}），"
            f"建议删误判 {viewed['cutFalsePositiveCount']} 张（{viewed['cutFalsePositiveRateLabel']}），"
            f"漏删 {viewed['missedCutCount']}，特别好对上 {viewed['bestMatchedCount']}、多报 {viewed['bestOverPredictedCount']}，"
            f"选准率 {viewed['bestPrecisionLabel']}，找回率 {viewed['bestRecallLabel']}，无结果 {viewed['missingResultCount']} 张")


def _format_run_message(version: str, m: Mapping[str, JsonValue], *, reused: bool) -> str:
    prefix = f"版本 {version} 已有同对照集评测结果" if reused else f"已完成版本 {version} 评测"
    parts = [
        f"对上 {m['matchedCount']}/{m['effectiveCount']}（{m['matchRateLabel']}）",
        f"建议删误判 {m['cutFalsePositiveCount']}/{m['predictedCutCount']}（{m['cutFalsePositiveRateLabel']}）",
        f"漏删 {m['missedCutCount']}",
        f"特别好对上 {m['bestMatchedCount']}、多报 {m['bestOverPredictedCount']}",
    ]
    if m["missingResultCount"] > 0:
        parts.append(f"无结果 {m['missingResultCount']} 张")
    if m.get("convertedThreeTierCount", 0) > 0:
        parts.append(f"其中三档旧答案换算 {m['convertedThreeTierCount']} 张")
    if m["cutFalsePositiveOver2Pct"]:
        parts.append("提醒：建议删误判率超过 2%")
    parts.append(f"特别好选准率 {m.get('bestPrecisionLabel', '样本不足')}，找回率 {m.get('bestRecallLabel', '样本不足')}")
    parts.append(_review_summary(m))
    parts.append("30 张只够开始比较，不代表已经学会")
    return f"{prefix}：{'，'.join(parts)}。"


def _activation_gate(bm, nm):
    match_rate_not_worse = (
        bm["effectiveCount"] > 0
        and nm["effectiveCount"] > 0
        and (nm["matchedCount"] * bm["effectiveCount"] >= bm["matchedCount"] * nm["effectiveCount"])
    )
    cut_fp_not_increased = nm["cutFalsePositiveCount"] <= bm["cutFalsePositiveCount"]
    enough_cases = nm["effectiveCount"] >= MIN_CASES_FOR_ACTIVATE
    short_by = max(0, MIN_CASES_FOR_ACTIVATE - nm["effectiveCount"])

    block_reasons: list[str] = []
    if nm["missingResultCount"] > 0:
        block_reasons.append(f"新版有 {nm['missingResultCount']} 张模型没给出结果")
    if bm["missingResultCount"] > 0:
        block_reasons.append(f"基准版有 {bm['missingResultCount']} 张模型没给出结果")
    if not enough_cases:
        block_reasons.append(f"有效对照只有 {nm['effectiveCount']} 张，不足 {MIN_CASES_FOR_ACTIVATE} 张（还差 {short_by} 张）")
    if not match_rate_not_worse:
        block_reasons.append("对上比例下降")
    if not cut_fp_not_increased:
        block_reasons.append("建议删误判张数增加")

    for label, denominator in (("选准率", "predictedBestCount"), ("找回率", "humanBestCount")):
        if not bm[denominator] or not nm[denominator]:
            block_reasons.append(f"特别好{label}样本不足")
        elif nm["bestMatchedCount"] * bm[denominator] < bm["bestMatchedCount"] * nm[denominator]:
            block_reasons.append(f"特别好{label}下降")
    return {"match_rate_not_worse": match_rate_not_worse,
            "cut_false_positive_not_increased": cut_fp_not_increased,
            "short_by": short_by, "block_reasons": block_reasons,
            "can_activate": not block_reasons}


def compare_versions(
    base_version: str,
    new_version: str,
    *,
    media_root: str | Path | None = None,
) -> JsonRecord:
    """Compare two evaluated prompt versions on identical cases and rules snapshots."""
    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        return {
            "ok": False,
            "code": "disk_disconnected",
            "message": "素材盘未挂载或已断开，无法比较版本。",
        }

    base_doc, base_err = _load_run_results(root, base_version)
    if base_err is not None or base_doc is None:
        return {
            "ok": False,
            "code": base_err or "eval_run_unreadable",
            "base_version": base_version,
            "new_version": new_version,
            "message": f"基准版本 {base_version} 尚未完成评测或结果不可读，无法比较。",
        }

    new_doc, new_err = _load_run_results(root, new_version)
    if new_err is not None or new_doc is None:
        return {
            "ok": False,
            "code": new_err or "eval_run_unreadable",
            "base_version": base_version,
            "new_version": new_version,
            "message": f"新版本 {new_version} 尚未完成评测或结果不可读，无法比较。",
        }

    differences: list[str] = []
    if base_doc["casesSha256"] != new_doc["casesSha256"]:
        differences.append("两版使用的对照集不同")
    if base_doc["rulesSha256"] != new_doc["rulesSha256"]:
        differences.append("两版使用的规则快照不同")

    if differences:
        if len(differences) == 2:
            code = "snapshot_mismatch"
        elif base_doc["casesSha256"] != new_doc["casesSha256"]:
            code = "cases_mismatch"
        else:
            code = "rules_mismatch"
        return {
            "ok": False,
            "code": code,
            "base_version": base_version,
            "new_version": new_version,
            "differences": differences,
            "base_cases_sha256": base_doc["casesSha256"],
            "new_cases_sha256": new_doc["casesSha256"],
            "base_rules_sha256": base_doc["rulesSha256"],
            "new_rules_sha256": new_doc["rulesSha256"],
            "message": f"拒绝比较（{'且'.join(differences)}），请用同一份对照集和规则快照重考。",
        }

    # Check against current cases.json so stale results after reference-set changes cannot pass off as current.
    current_cases, current_cases_sha, cases_err = _load_cases_file(root)
    if cases_err == "unreadable":
        return {
            "ok": False,
            "code": "cases_unreadable",
            "base_version": base_version,
            "new_version": new_version,
            "message": "当前对照集文件损坏或不可读，拒绝比较。",
        }
    if current_cases is None:
        return {"ok": False, "code": "cases_missing", "message": "当前对照集不存在，无法核实评测。"}
    if cases_err is None and current_cases_sha != new_doc["casesSha256"]:
        return {
            "ok": False,
            "code": "cases_changed",
            "base_version": base_version,
            "new_version": new_version,
            "current_cases_sha256": current_cases_sha,
            "evaluated_cases_sha256": new_doc["casesSha256"],
            "message": "当前对照集已变化，旧评测结果不能充数，请重新评测后再比较。",
        }

    try:
        _check_splits(current_cases)
    except ValueError as exc:
        return {"ok": False, "code": "split_conflict", "message": str(exc)}
    expected = [c for c in current_cases if c.get("set") == "exam"] or current_cases
    answers = {r["caseId"]: r["humanTier"] for r in expected}
    for doc in (base_doc, new_doc):
        rows = doc["items"]
        if (len(rows) != len(answers) or any(not isinstance(r, dict) for r in rows)
                or {r.get("caseId"): r.get("humanTier") for r in rows} != answers):
            return {"ok": False, "code": "cases_changed", "message": "结果名单或人工档与当前对照不一致。"}

    bm = _review_metrics(base_doc["items"])
    nm = _review_metrics(new_doc["items"])

    gate = _activation_gate(bm, nm)
    match_rate_not_worse = gate["match_rate_not_worse"]
    cut_fp_not_increased = gate["cut_false_positive_not_increased"]
    short_by = gate["short_by"]
    block_reasons = gate["block_reasons"]

    warnings: list[str] = []
    if "viewedMetrics" in bm and "viewedMetrics" in nm:
        viewed_gate = _activation_gate(bm["viewedMetrics"], nm["viewedMetrics"])
        if viewed_gate["can_activate"] != gate["can_activate"]:
            verdict = "可启用" if viewed_gate["can_activate"] else "不可启用"
            warnings.append(f"只算逐张看过的照片则{verdict}，与主分结论相反")
    if nm["cutFalsePositiveOver2Pct"]:
        warnings.append(f"建议删误判率 {nm['cutFalsePositiveRateLabel']} 超过 2%")

    match_rate_delta = (
        round(nm["matchRate"] - bm["matchRate"], 6)
        if bm["matchRate"] is not None and nm["matchRate"] is not None
        else None
    )
    cut_fp_delta = nm["cutFalsePositiveCount"] - bm["cutFalsePositiveCount"]
    can_activate = gate["can_activate"]

    summary_parts = [
        f"{MIN_CASES_FOR_ACTIVATE} 张仅是比较下限，不代表已学会",
        f"特别好选准率 {nm['bestPrecisionLabel']}，找回率 {nm['bestRecallLabel']}",
        f"{new_version} 对比 {base_version}：对上 {nm['matchRateLabel']}（原 {bm['matchRateLabel']}）",
        f"建议删误判 {nm['cutFalsePositiveCount']} 张/{nm['cutFalsePositiveRateLabel']}（原 {bm['cutFalsePositiveCount']} 张/{bm['cutFalsePositiveRateLabel']}）",
        f"漏删 {nm['missedCutCount']} 张（原 {bm['missedCutCount']}）",
        f"特别好对上 {nm['bestMatchedCount']}、多报 {nm['bestOverPredictedCount']}",
    ]
    if nm["missingResultCount"] > 0 or bm["missingResultCount"] > 0:
        summary_parts.append(f"无结果 新版 {nm['missingResultCount']} / 基准 {bm['missingResultCount']} 张")
    if nm.get("convertedThreeTierCount", 0) > 0:
        summary_parts.append(f"其中新版按三档旧答案换算 {nm['convertedThreeTierCount']} 张")
    summary_parts.extend(("基准" + _review_summary(bm), "新版" + _review_summary(nm)))
    if warnings:
        summary_parts.append(f"提醒：{'；'.join(warnings)}")
    if can_activate:
        summary_parts.append("满足启用条件")
    else:
        summary_parts.append(f"暂不可启用（{'，'.join(block_reasons)}）")

    return {
        "ok": True,
        "code": "ok",
        "base_version": base_version,
        "new_version": new_version,
        "cases_sha256": new_doc["casesSha256"],
        "rules_sha256": new_doc["rulesSha256"],
        "base_prompt_sha256": base_doc["promptSha256"],
        "new_prompt_sha256": new_doc["promptSha256"],
        "base_metrics": bm,
        "new_metrics": nm,
        "match_rate_delta": match_rate_delta,
        "cut_false_positive_delta": cut_fp_delta,
        "match_rate_not_worse": match_rate_not_worse,
        "cut_false_positive_not_increased": cut_fp_not_increased,
        "required_case_count": MIN_CASES_FOR_ACTIVATE,
        "short_by": short_by,
        "can_activate": can_activate,
        "block_reasons": block_reasons,
        "warnings": warnings,
        "message": "，".join(summary_parts) + "。",
    }


def activate_version(
    version: str,
    *,
    media_root: str | Path | None = None,
) -> JsonRecord:
    """Activate a prompt version if it meets sample-size, completeness, and non-regression gates."""
    valid_version = _validate_version_name(version)
    if valid_version is None:
        return {
            "ok": False,
            "code": "invalid_version",
            "message": f"不认识的判图说明版本：{version}。",
        }
    try:
        photos_viewing._read_judge_prompt(valid_version)
    except (OSError, ValueError):
        return {
            "ok": False,
            "code": "judge_prompt_unreadable",
            "message": f"判图说明 {valid_version} 读不到或内容为空，不能启用。",
        }

    root = local_media_root(media_root)
    vol_identity, vol_err = photos_album_pull.capture_volume_identity(root)
    if vol_err or vol_identity is None:
        return {
            "ok": False,
            "code": "disk_disconnected",
            "message": "素材盘未挂载或已断开，无法启用版本。",
        }

    try:
        eval_root = _ensure_private_dir_chain(root, ".desk-state", "photo-judge-eval")
    except OSError:
        return {
            "ok": False,
            "code": "eval_dir_unwritable",
            "message": "对照集目录不可写或存在非法链接，无法启用版本。",
        }

    lock_path = eval_root / ".eval.lock"
    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
        if not acquired:
            return {
                "ok": False,
                "code": "busy",
                "message": "对照集目录正被另一个操作占用，请稍后再试。",
            }

        current_version, active_err = photos_viewing.resolve_active_prompt_version(root)
        if active_err is not None or current_version is None:
            return {
                "ok": False,
                "code": active_err or "active_version_unreadable",
                "message": "当前启用版本文件损坏或版本无效，拒绝继续启用。",
            }

        cmp_res = compare_versions(current_version, valid_version, media_root=root)
        if not cmp_res.get("ok"):
            return cmp_res

        bm = cmp_res["base_metrics"]
        nm = cmp_res["new_metrics"]

        details = " " + _review_summary(nm) + "".join("，提醒：" + w for w in cmp_res["warnings"])
        if nm["missingResultCount"] > 0 or bm["missingResultCount"] > 0:
            return {
                "ok": False,
                "code": "missing_model_results",
                "version": valid_version,
                "previous_version": current_version,
                "base_metrics": bm,
                "new_metrics": nm,
                "message": (
                    f"模型没给出结果的张数不为零（新版 {nm['missingResultCount']} 张、当前版 {bm['missingResultCount']} 张），不能启用。" + details
                ),
            }

        if nm["effectiveCount"] < MIN_CASES_FOR_ACTIVATE:
            short_by = MIN_CASES_FOR_ACTIVATE - nm["effectiveCount"]
            return {
                "ok": False,
                "code": "insufficient_cases",
                "version": valid_version,
                "previous_version": current_version,
                "required_case_count": MIN_CASES_FOR_ACTIVATE,
                "actual_case_count": nm["effectiveCount"],
                "short_by": short_by,
                "base_metrics": bm,
                "new_metrics": nm,
                "message": f"有效对照只有 {nm['effectiveCount']} 张，不足 {MIN_CASES_FOR_ACTIVATE} 张，还差 {short_by} 张，不能启用。" + details,
            }

        if not cmp_res["can_activate"]:
            return {"ok": False, "code": "regression_detected", "version": valid_version,
                    "previous_version": current_version, "base_metrics": bm, "new_metrics": nm,
                    "match_rate_not_worse": cmp_res["match_rate_not_worse"],
                    "cut_false_positive_not_increased": cmp_res["cut_false_positive_not_increased"],
                    "message": cmp_res["message"]}

        activated_at = _now_utc_iso()
        active_doc = {
            "schemaVersion": SCHEMA_VERSION,
            "version": valid_version,
            "previousVersion": current_version,
            "activatedAt": activated_at,
            "casesSha256": cmp_res["cases_sha256"],
            "caseCount": nm["effectiveCount"],
            "rulesSha256": cmp_res["rules_sha256"],
            "promptSha256": cmp_res["new_prompt_sha256"],
            "baseMetrics": bm,
            "newMetrics": nm,
        }
        active_path = eval_root / "active-version.json"
        try:
            photos_album_pull.verify_volume_identity(root, vol_identity)
            _write_private_json(active_path, active_doc)
        except OSError:
            return {
                "ok": False,
                "code": "disk_disconnected",
                "message": "写入启用版本文件时磁盘断开或不可写。",
            }

        warnings = list(cmp_res.get("warnings") or [])
        return {
            "ok": True,
            "code": "ok",
            "version": valid_version,
            "previous_version": current_version,
            "activated_at": activated_at,
            "active_version_file": str(active_path),
            "cases_sha256": cmp_res["cases_sha256"],
            "rules_sha256": cmp_res["rules_sha256"],
            "base_metrics": bm,
            "new_metrics": nm,
            "warnings": warnings,
            "message": (
                f"已启用判图版本 {valid_version}（上一版 {current_version}，"
                f"对上 {nm['matchRateLabel']}，建议删误判 {nm['cutFalsePositiveCount']} 张/{nm['cutFalsePositiveRateLabel']}）{details}。"
            ),
        }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="照片判图对照集收集、版本重判、指标比较与启用。"
    )
    parser.add_argument("--media-root", dest="top_media_root", default=None, help="可选素材根路径")
    parser.add_argument("--json", dest="top_json", action="store_true", help="输出结构化 JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    p_collect = sub.add_parser("collect", help="收集已提交的分档决定进对照集")
    p_collect.add_argument("--media-root", default=None, help="可选素材根路径")
    p_collect.add_argument("--json", action="store_true", help="输出结构化 JSON")

    direct = sub.add_parser("collect-direct", help="收集直接发出的批次")
    for name in ("sent", "judged", "decisions"):
        direct.add_argument("--" + name, required=True)
    direct.add_argument("--shown")
    direct.add_argument("--media-root")
    direct.add_argument("--json", action="store_true")

    p_run = sub.add_parser("run", help="拿对照集重判指定说明版本")
    p_run.add_argument("--version", required=True, help="说明版本，如 v1.1 或 v1.3")
    p_run.add_argument("--timeout", type=float, default=None, help="单次看图超时秒数")
    p_run.add_argument("--rerun", action="store_true", help="忽略已有结果重新评测")
    p_run.add_argument("--media-root", default=None, help="可选素材根路径")
    p_run.add_argument("--json", action="store_true", help="输出结构化 JSON")

    for collector in (p_collect, direct):
        collector.add_argument("--exam-trip", action="append", dest="exam_trips")

    p_run.add_argument("--attempt", type=int)
    stability = sub.add_parser("stability")
    stability.add_argument("--version", required=True)
    stability.add_argument("--times", type=int, default=3)
    stability.add_argument("--rerun", action="store_true")
    stability.add_argument("--media-root")
    stability.add_argument("--json", action="store_true")
    for command in (p_run, stability):
        command.add_argument("--roster")
        command.add_argument("--rules")
        command.add_argument("--seed", type=int, default=42)

    p_cmp = sub.add_parser("compare", help="比较两个已评测版本的指标")
    p_cmp.add_argument("--base", required=True, help="基准版本")
    p_cmp.add_argument("--new", required=True, help="新版本")
    p_cmp.add_argument("--media-root", default=None, help="可选素材根路径")
    p_cmp.add_argument("--json", action="store_true", help="输出结构化 JSON")

    p_act = sub.add_parser("activate", help="在满足条件时启用指定版本")
    p_act.add_argument("--version", required=True, help="要启用的版本")
    p_act.add_argument("--media-root", default=None, help="可选素材根路径")
    p_act.add_argument("--json", action="store_true", help="输出结构化 JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    media_root = getattr(args, "media_root", None) or getattr(args, "top_media_root", None)
    as_json = bool(getattr(args, "json", False) or getattr(args, "top_json", False))

    rules = None
    if getattr(args, "rules", None):
        snapshot, error = _read_json_strict(Path(args.rules))
        if error or not isinstance(snapshot, dict) or not isinstance(snapshot.get("rules"), list):
            parser.error("规则文件需含 rules 数组")
        rules = snapshot["rules"]
    if args.command == "collect":
        result = collect_cases(media_root=media_root, exam_trips=args.exam_trips)
    elif args.command == "collect-direct":
        result = collect_direct_cases(args.sent, args.judged, args.decisions, shown=args.shown, media_root=media_root, exam_trips=args.exam_trips)
    elif args.command == "run":
        result = run_version(
            args.version,
            media_root=media_root,
            timeout_sec=args.timeout,
            rerun=bool(args.rerun), attempt=args.attempt, seed=args.seed, roster=args.roster, rules=rules,
        )
    elif args.command == "stability":
        result = run_stability(args.version, times=args.times, seed=args.seed, roster=args.roster, rules=rules,
                               media_root=media_root, rerun=args.rerun)
    elif args.command == "compare":
        result = compare_versions(args.base, args.new, media_root=media_root)
    elif args.command == "activate":
        result = activate_version(args.version, media_root=media_root)
    else:
        result = {"ok": False, "code": "invalid_argument", "message": "未知子命令。"}

    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        msg = str(result.get("message") or ("完成。" if result.get("ok") else "失败。"))
        print(" ".join(msg.splitlines()))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Read-only lookup of photo triage judgments indexed by original content SHA-256."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue


_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import re
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from intake import phone_pack, photos_album_pull, photos_triage
from runtime_paths import local_media_root


DECIDED_BY_HUMAN = "human"
DECIDED_BY_JUDGE = "photo_judge"

TIER_BY_HUMAN = "human"
TIER_BY_JUDGE = "photo_judge"
TIER_BY_MODEL = "model"
TIER_BY_METADATA = "metadata"
LOCKED_TIER_SOURCES = frozenset({TIER_BY_HUMAN, TIER_BY_JUDGE})

SOURCE_KIND_FOLDER = photos_triage.SOURCE_KIND_FOLDER
SOURCE_KIND_ICLOUD = photos_triage.SOURCE_KIND_ICLOUD
VALID_TIERS = photos_triage.VALID_TIERS

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def folder_sha256(local_identifier: JsonValue) -> str | None:
    """Extract lowercase SHA-256 from a local-folder identifier (folder:sha256:<hex>)."""
    if not photos_triage.is_folder_local_id(local_identifier):
        return None
    digest = local_identifier[len(photos_triage.FOLDER_ID_PREFIX):].lower()
    return digest if _HEX64_RE.fullmatch(digest) else None


def normalize_tier_by(raw: JsonValue, *, fallback: str = TIER_BY_METADATA) -> str:
    """Normalize tier provenance into human / photo_judge / model / metadata."""
    if not isinstance(raw, str):
        return fallback
    val = raw.strip().lower()
    if val in ("human", "manual", "phone_human"):
        return TIER_BY_HUMAN
    if val in ("photo_judge", "judge"):
        return TIER_BY_JUDGE
    if val == "model":
        return TIER_BY_MODEL
    if val == "metadata":
        return TIER_BY_METADATA
    return fallback


def is_locked_tier_source(tier_by: JsonValue) -> bool:
    """Return True when tier was decided by a human or photo judge."""
    return isinstance(tier_by, str) and normalize_tier_by(tier_by, fallback="") in LOCKED_TIER_SOURCES


def _parse_ts(raw: JsonValue) -> float:
    dt = photos_triage._parse_datetime(raw)
    if dt is None:
        return float("-inf")
    return dt.timestamp()


def _load_icloud_sha_map(media_root: Path) -> tuple[dict[str, tuple[str, ...]], str | None]:
    """Read photos-album-pull ledger and map ledgerKey -> original file SHA-256 tuple."""
    ledger_path = media_root / ".desk-state" / "photos-album-pull.json"
    ledger, err = photos_album_pull._load_ledger(ledger_path, media_root)
    if err is not None or ledger is None:
        return {}, err or "ledger_unreadable"

    mapping: dict[str, tuple[str, ...]] = {}
    for key, entry in (ledger.get("entries") or {}).items():
        if not isinstance(key, str) or not isinstance(entry, Mapping):
            continue
        shas: list[str] = []
        seen: set[str] = set()
        for frow in entry.get("files") or ():
            if not isinstance(frow, Mapping):
                continue
            digest = frow.get("sha256")
            if isinstance(digest, str):
                norm = digest.strip().lower()
                if _HEX64_RE.fullmatch(norm) and norm not in seen:
                    seen.add(norm)
                    shas.append(norm)
        if shas:
            mapping[key] = tuple(shas)
    return mapping, None


def _resolve_item_shas(
    item: Mapping[str, JsonValue],
    source_kind: str,
    ledger_map: Mapping[str, tuple[str, ...]],
) -> tuple[str, ...]:
    lid = item.get("localIdentifier")
    if not isinstance(lid, str) or not lid:
        return ()
    if source_kind == SOURCE_KIND_FOLDER:
        digest = folder_sha256(lid)
        return (digest,) if digest else ()
    # iCloud Photos: only match originals verified in the pull ledger; never substitute preview digests.
    mod_raw = item.get("modificationDate")
    mod_date = mod_raw if isinstance(mod_raw, str) else None
    key = photos_album_pull._ledger_key(lid, mod_date)
    return ledger_map.get(key, ())


def _build_judgment_record(
    batch: Mapping[str, JsonValue],
    item: Mapping[str, JsonValue],
    human_row: Mapping[str, JsonValue] | None,
    sha256: str,
) -> JsonRecord | None:
    if isinstance(human_row, Mapping):
        raw_tier = human_row.get("humanTier")
        if raw_tier not in photos_triage.ALL_VALID_TIERS:
            return None
        override_reason = str(human_row.get("overrideReason") or "").strip()
        if override_reason:
            tier_reason = override_reason
        elif raw_tier == human_row.get("suggestedTier"):
            tier_reason = str(human_row.get("suggestedReason") or item.get("detail") or "").strip()
        else:
            tier_reason = ""
        decided_by = DECIDED_BY_HUMAN
        decided_at = str(human_row.get("decidedAt") or batch.get("created_at") or "")
        unsure = False
        review_mode = str(human_row.get("reviewMode") or "")
    else:
        raw_tier = item.get("suggestedTier")
        if raw_tier not in photos_triage.ALL_VALID_TIERS:
            return None
        tier_reason = str(item.get("detail") or "").strip()
        decided_by = DECIDED_BY_JUDGE
        decided_at = str(batch.get("created_at") or "")
        unsure = bool(item.get("unsure"))
        review_mode = ""

    if raw_tier in photos_triage.TIER4_TO_DESK_TIER:
        tier = photos_triage.TIER4_TO_DESK_TIER[raw_tier]
        tier4 = raw_tier
    else:
        tier = raw_tier
        tier4 = ""

    from media_ops.rename_media_file import _photo_place

    info = item.get("info")
    info = info if isinstance(info, Mapping) else {}
    # Check the evidence before flattening the record and dropping the transcription.
    naming_fields = {}
    place = _photo_place(info, item.get("place"))
    # An explicitly rejected place must stay blank even if a later model repeats it.
    if place or (isinstance(info.get("place"), str) and info["place"].strip()):
        naming_fields["place"] = place
    event = info.get("event")
    if isinstance(event, str) and event.strip():
        naming_fields["event"] = event
    wire = phone_pack._TIER4_CN_TO_WIRE
    rules = {}
    if "dest" not in item and item.get("rule") and photos_triage.is_four_tier_batch(batch):
        rules = phone_pack._load_rulebook_index()[1]
    dest = phone_pack._resolve_dest(item, wire.get(item.get("suggestedTier")), rules)
    choices = phone_pack._naming_rules()["destByTier"][dest]
    return {
        "sha256": sha256,
        "dest": choices.get(wire.get(raw_tier), choices["*"]),
        **naming_fields,
        "tier": tier,
        "tier4": tier4,
        "tierReason": tier_reason,
        "picture": str(item.get("picture") or "").strip(),
        "flaw": str(item.get("flaw") or "").strip(),
        "decidedBy": decided_by,
        "promptVersion": str(batch.get("judgePromptVersion") or "").strip(),
        "sourceKind": photos_triage.batch_source_kind(batch),
        "batchId": str(batch.get("batch_id") or ""),
        "decidedAt": decided_at,
        "unsure": unsure,
        "reasonCode": str(item.get("reasonCode") or ""),
        "reasonLabel": str(item.get("reasonLabel") or ""),
        "reviewMode": review_mode,
    }


def _candidate_rank(record: Mapping[str, JsonValue]) -> tuple[int, float, str]:
    is_human = 1 if record.get("decidedBy") == DECIDED_BY_HUMAN else 0
    return (is_human, _parse_ts(record.get("decidedAt")), str(record.get("batchId") or ""))


def _dir_looks_like_broken_batch(entry: Path) -> bool:
    try:
        for child in entry.iterdir():
            if child.name in ("decisions", "viewing", "batch.json"):
                return True
        return False
    except OSError:
        return True


def load_judgments(
    media_root: str | Path | None = None,
    *,
    sha256s: Collection[str] | None = None,
) -> JsonRecord:
    """Read photo triage batches and return judgments keyed by original SHA-256.

    Never writes to disk and never raises on unreadable batches: unreadable batches
    are omitted from ``bySha256`` and counted honestly in ``unreadableCount``.
    """
    filter_shas: set[str] | None = None
    if sha256s is not None:
        filter_shas = {
            s.strip().lower()
            for s in sha256s
            if isinstance(s, str) and _HEX64_RE.fullmatch(s.strip().lower())
        }

    root = local_media_root(media_root)
    triage_root = photos_triage._triage_root(root)
    unreadable_batches: list[dict[str, str]] = []

    if triage_root.is_symlink():
        unreadable_batches.append({"batchId": "", "reason": "triage_root_unreadable"})
        return {
            "status": "degraded",
            "bySha256": {},
            "unreadableCount": 1,
            "unreadableBatches": unreadable_batches,
            "ledgerError": None,
            "scannedBatches": 0,
        }

    if not triage_root.exists():
        return {
            "status": "empty",
            "bySha256": {},
            "unreadableCount": 0,
            "unreadableBatches": [],
            "ledgerError": None,
            "scannedBatches": 0,
        }

    if not triage_root.is_dir():
        unreadable_batches.append({"batchId": "", "reason": "triage_root_unreadable"})
        return {
            "status": "degraded",
            "bySha256": {},
            "unreadableCount": 1,
            "unreadableBatches": unreadable_batches,
            "ledgerError": None,
            "scannedBatches": 0,
        }

    try:
        entries = sorted(triage_root.iterdir(), key=lambda p: p.name)
    except OSError:
        unreadable_batches.append({"batchId": "", "reason": "triage_root_unreadable"})
        return {
            "status": "degraded",
            "bySha256": {},
            "unreadableCount": 1,
            "unreadableBatches": unreadable_batches,
            "ledgerError": None,
            "scannedBatches": 0,
        }

    best: dict[str, dict[str, Any]] = {}
    corrections = {}
    scanned_batches = 0
    ledger_loaded = False
    ledger_map: dict[str, tuple[str, ...]] = {}
    ledger_error: str | None = None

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
        if source_kind == SOURCE_KIND_ICLOUD:
            if not ledger_loaded:
                ledger_map, ledger_error = _load_icloud_sha_map(root)
                ledger_loaded = True
            if ledger_error is not None:
                unreadable_batches.append({"batchId": entry.name, "reason": ledger_error})
                continue

        for item in batch.get("items") or ():
            if not isinstance(item, Mapping):
                continue
            lid = item.get("localIdentifier")
            if not isinstance(lid, str) or not lid:
                continue
            shas = _resolve_item_shas(item, source_kind, ledger_map)
            if not shas:
                continue
            human_row = history.latest.get(lid)
            for sha in shas:
                if filter_shas is not None and sha not in filter_shas:
                    continue
                rec = _build_judgment_record(batch, item, human_row, sha)
                if rec is None:
                    continue
                rank = _candidate_rank(rec)
                if lid in history.naming:
                    fields = corrections.setdefault(sha, {})
                    for key, value in history.naming[lid].items():
                        if key not in fields or rank > fields[key][0]:
                            fields[key] = (rank, value)
                existing = best.get(sha)
                if existing is None or _candidate_rank(rec) > _candidate_rank(existing):
                    best[sha] = rec

    for sha, fields in corrections.items():
        best[sha]["humanNaming"] = {key: pair[1] for key, pair in fields.items()}

    unreadable_count = len(unreadable_batches)
    status = "degraded" if unreadable_count else ("ok" if scanned_batches > 0 else "empty")
    return {
        "status": status,
        "bySha256": best,
        "unreadableCount": unreadable_count,
        "unreadableBatches": unreadable_batches,
        "ledgerError": ledger_error,
        "scannedBatches": scanned_batches,
    }

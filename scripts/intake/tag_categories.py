#!/usr/bin/env python3
"""Tag categories, deterministic text backfill, quota-guarded AI fill, and human edits.

Stores categories in ``<state_dir>/tag-categories.json`` and persists all index edits
under ``asset_library_index._locked`` using atomic writes. Human tags and explicit
``tagEdits`` removals are never overwritten by program backfill or AI fill.
"""
from __future__ import annotations

from typing import Protocol
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


class TextModel(Protocol):
    def __call__(self, prompt: str, scope: str, text: str) -> JsonValue: ...


from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import secrets
import sys
from typing import Any, Callable

_SCRIPTS_ROOT = str(Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT not in sys.path:
    sys.path.insert(0, _SCRIPTS_ROOT)

try:
    from scripts.atomic_write import write_json_atomic
    from scripts.intake import asset_library_index, text_search
    from scripts.media import stable_json_hash
except ImportError:
    from atomic_write import write_json_atomic  # type: ignore
    from intake import asset_library_index, text_search  # type: ignore
    from media import stable_json_hash  # type: ignore

from studio.desk.sessions import DeskError, _locked

PROMPT_TEMPLATE_PATH = (
    Path(__file__).resolve().parents[1] / "prompt-templates" / "tag-fill-prompt.md"
)

CATEGORIES_FILENAME = "tag-categories.json"
SAVE_JOURNAL_FILENAME = "tag-save-journal.json"
FILL_PROGRESS_FILENAME = "tag-fill-progress.json"
ADD_KEYS_FILENAME = "tag-add-keys.json"
FILL_BATCH_SIZE = 40
MAX_LABEL_LEN = 20
MAX_FACTS_LEN = 500
MAX_CATEGORIES = 64
MAX_TERMS_PER_CATEGORY = 64
MAX_JOURNAL_ENTRIES = 200

BUILTIN_CATEGORIES: tuple[JsonRecord, ...] = (
    {"id": "what", "name": "拍的什么", "terms": [], "builtin": True},
    {"id": "use", "name": "能用在哪", "terms": [], "builtin": True},
    {"id": "quality", "name": "画质", "terms": [], "builtin": True},
    {"id": "public", "name": "能不能公开", "terms": ["可以", "先别公开"], "builtin": True},
)
READ_ONLY_CATEGORY_IDS = frozenset({"quality"})
_PUBLIC_STATUS_VALUES = frozenset({"可以", "先别公开"})
_QUALITY_ISSUE_WORDS = (
    "偏暗", "太暗", "过曝", "欠曝", "模糊", "有点糊", "很糊", "失焦",
    "有点抖", "很抖", "抖动", "晃动", "待防抖", "待修", "噪点", "偏色", "逆光糊",
)
_QUALITY_CLEAN_NOTE = "程序量的，这一段没毛病"
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


class TagCategoryError(DeskError):
    """Domain error with safe Chinese operator message."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _state_dir(app: StudioApplication) -> Path:
    raw = getattr(app, "state_dir", None)
    if raw is None:
        store = getattr(app, "store", None)
        raw = getattr(store, "state_dir", None)
    if raw is None:
        from media_ops.scan_media_manifest import staging_root
        return staging_root()
    return Path(raw)


def _index_path(app: StudioApplication) -> Path:
    raw = getattr(app, "asset_index_path", None)
    if raw is not None:
        return Path(raw)
    try:
        from runtime_paths import local_media_root
    except ImportError:
        from scripts.runtime_paths import local_media_root  # type: ignore
    return Path(local_media_root()) / asset_library_index.INDEX_NAME


def _categories_path(app: StudioApplication) -> Path:
    return _state_dir(app) / CATEGORIES_FILENAME


def _save_journal_path(app: StudioApplication) -> Path:
    return _state_dir(app) / SAVE_JOURNAL_FILENAME


def _fill_progress_path(app: StudioApplication) -> Path:
    return _state_dir(app) / FILL_PROGRESS_FILENAME


def _add_keys_path(app: StudioApplication) -> Path:
    return _state_dir(app) / ADD_KEYS_FILENAME


def _default_categories_doc() -> JsonRecord:
    return {
        "schema": 1,
        "revision": 0,
        "categories": [deepcopy(item) for item in BUILTIN_CATEGORIES],
    }


def _validate_categories_doc(data: JsonValue) -> JsonRecord:
    if not isinstance(data, dict):
        raise TagCategoryError(503, "tags_unreadable", "标签类别读不到，原来的标签没有动。")
    if data.get("schema") != 1:
        raise TagCategoryError(503, "tags_unreadable", "标签类别版本不对，原来的标签没有动。")
    rev = data.get("revision")
    if isinstance(rev, bool) or not isinstance(rev, int) or rev < 0:
        raise TagCategoryError(503, "tags_unreadable", "标签类别读不到，原来的标签没有动。")
    raw_cats = data.get("categories")
    if not isinstance(raw_cats, list):
        raise TagCategoryError(503, "tags_unreadable", "标签类别读不到，原来的标签没有动。")

    cleaned: list[JsonRecord] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for item in raw_cats:
        if not isinstance(item, dict):
            raise TagCategoryError(503, "tags_unreadable", "标签类别读不到，原来的标签没有动。")
        cid = item.get("id")
        name = item.get("name")
        terms = item.get("terms")
        builtin = item.get("builtin")
        if (
            not isinstance(cid, str) or not cid.strip()
            or not isinstance(name, str) or not name.strip()
            or not isinstance(terms, list) or not all(isinstance(t, str) for t in terms)
            or not isinstance(builtin, bool)
        ):
            raise TagCategoryError(503, "tags_unreadable", "标签类别读不到，原来的标签没有动。")
        cid_clean = cid.strip()
        name_clean = name.strip()
        norm_name = name_clean.casefold()
        if cid_clean in seen_ids or norm_name in seen_names:
            raise TagCategoryError(503, "tags_unreadable", "标签类别有重复，原来的标签没有动。")
        seen_ids.add(cid_clean)
        seen_names.add(norm_name)
        cleaned.append({
            "id": cid_clean,
            "name": name_clean,
            "terms": list(dict.fromkeys(t.strip() for t in terms if t.strip())),
            "builtin": builtin,
        })

    # Ensure the four builtin categories always appear in canonical order even if an older file omitted one.
    existing_ids = {c["id"] for c in cleaned}
    for builtin_cat in BUILTIN_CATEGORIES:
        if builtin_cat["id"] not in existing_ids:
            cleaned.insert(0, deepcopy(builtin_cat))
    by_id = {c["id"]: c for c in cleaned}
    ordered = [by_id[b["id"]] for b in BUILTIN_CATEGORIES if b["id"] in by_id]
    builtin_id_set = {b["id"] for b in BUILTIN_CATEGORIES}
    ordered.extend(c for c in cleaned if c["id"] not in builtin_id_set)
    return {"schema": 1, "revision": rev, "categories": ordered}


def _read_categories(app: StudioApplication) -> JsonRecord:
    path = _categories_path(app)
    if not path.exists():
        return _default_categories_doc()
    if path.is_symlink() or not path.is_file():
        raise TagCategoryError(503, "tags_unreadable", "标签类别读不到，原来的标签没有动。")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TagCategoryError(503, "tags_unreadable", "标签类别读不到，原来的标签没有动。") from exc
    return _validate_categories_doc(data)


def _write_categories(app: StudioApplication, doc: JsonRecord) -> None:
    path = _categories_path(app)
    write_json_atomic(path, doc, random_temp=True, fsync=True, allow_nan=False)


def _read_json_dict(path: Path, *, default: JsonRecord) -> JsonRecord:
    if not path.exists():
        return deepcopy(default)
    if path.is_symlink() or not path.is_file():
        raise TagCategoryError(503, "tags_unreadable", "标签记录读不到，原来的标签没有动。")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TagCategoryError(503, "tags_unreadable", "标签记录读不到，原来的标签没有动。") from exc
    if not isinstance(data, dict):
        raise TagCategoryError(503, "tags_unreadable", "标签记录读不到，原来的标签没有动。")
    return data


def _trim_dict_tail(mapping: JsonRecord, limit: int = MAX_JOURNAL_ENTRIES) -> JsonRecord:
    if len(mapping) <= limit:
        return mapping
    return dict(list(mapping.items())[-limit:])


def _asset_revision(asset: JsonRecord, latest: JsonRecord | None = None) -> int:
    """Stable per-asset integer revision so unrelated index writes do not conflict."""
    ver = latest if latest is not None else (asset["versions"][-1] if asset.get("versions") else {})
    payload = {
        "version": int(ver.get("version") or 1),
        "tags": ver.get("tags") or [],
        "tagEdits": _collect_tag_edits(asset, ver),
        "facts": str(ver.get("facts") or ""),
        "factsBy": asset.get("factsBy") or ver.get("factsBy"),
        "public_status": str(asset.get("public_status") or "还没定"),
    }
    return int(stable_json_hash(payload)[:12], 16)


def _load_index_or_empty(app: StudioApplication) -> tuple[Path, JsonRecord]:
    idx_path = _index_path(app)
    if not idx_path.exists():
        return idx_path, asset_library_index.empty_index()
    try:
        return idx_path, asset_library_index.load_index(idx_path)
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
        raise TagCategoryError(503, "tags_unreadable", "素材索引读不到，原来的标签没有动。") from exc


def _read_index_strict(idx_path: Path) -> JsonRecord:
    if not idx_path.exists():
        raise TagCategoryError(404, "asset_not_found", "没找到这份素材。")
    try:
        raw = asset_library_index._read(idx_path)
        return asset_library_index._upgrade(raw)
    except FileNotFoundError as exc:
        raise TagCategoryError(404, "asset_not_found", "没找到这份素材。") from exc
    except (asset_library_index.AssetIndexError, OSError, ValueError, TypeError) as exc:
        raise TagCategoryError(503, "tags_unreadable", "素材索引读不到，原来的标签没有动。") from exc


def _synonyms_map() -> dict[str, tuple[str, ...]]:
    try:
        return text_search._synonyms()
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _use_terms_set(synonyms: dict[str, tuple[str, ...]]) -> set[str]:
    return text_search._use_terms(synonyms)


def _cat_is_readonly(cat: JsonRecord) -> bool:
    return cat.get("id") in READ_ONLY_CATEGORY_IDS


def _resolve_category(cats_doc: JsonRecord, raw_cat: str) -> JsonRecord | None:
    if not isinstance(raw_cat, str):
        return None
    needle = raw_cat.strip()
    if not needle:
        return None
    needle_cf = needle.casefold()
    for cat in cats_doc["categories"]:
        if cat["id"] == needle or cat["id"].casefold() == needle_cf:
            return cat
        if cat["name"] == needle or cat["name"].casefold() == needle_cf:
            return cat
    return None


def _map_tag_category_id(
    raw_category: str,
    value: str,
    cats_doc: JsonRecord,
    use_terms: set[str],
) -> str:
    cat_clean = (raw_category or "free").strip()
    if cat_clean == "free":
        return "use" if text_search._normal(value.strip()) in use_terms else "what"
    resolved = _resolve_category(cats_doc, cat_clean)
    if resolved is not None:
        return resolved["id"]
    return "what"


def _normalize_source(raw_source: JsonValue) -> str:
    if isinstance(raw_source, str) and raw_source in ("human", "ai", "program"):
        return raw_source
    if raw_source in ("manual", "legacy"):
        return "ai"
    return "ai"


def _validate_label_text(value: JsonValue, *, field_name: str = "标签") -> str:
    if not isinstance(value, str):
        raise TagCategoryError(422, "invalid_label", f"{field_name}不能为空，也不能超过 {MAX_LABEL_LEN} 个字。")
    cleaned = value.strip()
    if not cleaned:
        raise TagCategoryError(422, "invalid_label", f"{field_name}不能为空。")
    if len(cleaned) > MAX_LABEL_LEN:
        raise TagCategoryError(422, "invalid_label", f"{field_name}不能超过 {MAX_LABEL_LEN} 个字。")
    return cleaned


def _collect_tag_edits(asset: JsonRecord, latest: JsonRecord) -> list[JsonRecord]:
    edits: list[JsonValue] = []
    if isinstance(asset.get("tagEdits"), list):
        edits.extend(asset["tagEdits"])
    if isinstance(latest.get("tagEdits"), list):
        edits.extend(latest["tagEdits"])
    out: list[JsonRecord] = []
    for item in edits:
        if isinstance(item, dict) and isinstance(item.get("value"), str) and item.get("action") in ("add", "remove"):
            out.append(dict(item))
    return out


def _removed_values(edits: list[JsonRecord], *, category_id: str | None = None, cats_doc: JsonRecord | None = None) -> set[str]:
    removed: set[str] = set()
    for edit in edits:
        val = edit["value"].strip()
        if not val:
            continue
        if category_id is not None and cats_doc is not None and edit.get("category"):
            resolved = _resolve_category(cats_doc, str(edit["category"]))
            if resolved is not None and resolved["id"] != category_id:
                continue
        if edit["action"] == "remove":
            removed.add(val)
        elif edit["action"] == "add":
            removed.discard(val)
    return removed


def _asset_text_corpus(asset: JsonRecord, latest: JsonRecord) -> str:
    parts: list[str] = []
    for field in (asset.get("title"), latest.get("facts"), latest.get("story"), latest.get("fit")):
        if isinstance(field, str) and field.strip():
            parts.append(field.strip())
    for seg in latest.get("segments") or []:
        if not isinstance(seg, dict):
            continue
        for key in ("visual", "text", "reason", "画面", "说的话", "镜头"):
            val = seg.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
    for line in latest.get("speech") or []:
        if not isinstance(line, dict):
            continue
        val = line.get("text")
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    return "\n".join(parts)


def _quality_note(asset: JsonRecord, latest: JsonRecord, quality_tags: list[dict[str, str]]) -> str:
    found: list[str] = []
    segs = [s for s in (latest.get("segments") or []) if isinstance(s, dict)]
    if segs:
        # Match clipview.js default segment selection (bestSegment index, else first best=True, else first segment).
        best_idx = latest.get("bestSegment")
        if best_idx is None:
            best_idx = asset.get("bestSegment")
        if isinstance(best_idx, int) and not isinstance(best_idx, bool) and 0 <= best_idx < len(segs):
            chosen = segs[best_idx]
        else:
            chosen = next((s for s in segs if s.get("best")), segs[0])
        text = " ".join(
            str(x) for x in (
                chosen.get("steady") or "",
                chosen.get("visual") or "",
                chosen.get("text") or "",
                chosen.get("reason") or "",
                "有点晃" if chosen.get("stable") is False else "",
            )
        )
    else:
        for tag in quality_tags:
            val = tag.get("value", "").strip()
            if val and val not in found:
                found.append(val)
        text = " ".join(
            str(x) for x in (
                latest.get("facts", ""),
                latest.get("fit", ""),
                " ".join(str(a.get("text") or a.get("label") or "") for a in (latest.get("annotations") or []) if isinstance(a, dict)),
            )
        )
    for word in _QUALITY_ISSUE_WORDS:
        if word in text and word not in found:
            found.append(word)
    if not found:
        return _QUALITY_CLEAN_NOTE
    return "程序量的：" + "、".join(found)


def _build_rows(
    asset: JsonRecord,
    latest: JsonRecord,
    cats_doc: JsonRecord,
    use_terms: set[str],
) -> list[JsonRecord]:
    grouped: dict[str, list[dict[str, str]]] = {cat["id"]: [] for cat in cats_doc["categories"]}
    seen_per_cat: dict[str, set[str]] = {cat["id"]: set() for cat in cats_doc["categories"]}

    for raw_tag in latest.get("tags") or []:
        if isinstance(raw_tag, dict):
            val = raw_tag.get("value")
            if not isinstance(val, str) or not val.strip():
                continue
            val_clean = val.strip()
            cat_id = _map_tag_category_id(str(raw_tag.get("category") or "free"), val_clean, cats_doc, use_terms)
            src = _normalize_source(raw_tag.get("source"))
        elif isinstance(raw_tag, str) and raw_tag.strip():
            val_clean = raw_tag.strip()
            cat_id = _map_tag_category_id("free", val_clean, cats_doc, use_terms)
            src = "ai"
        else:
            continue
        if cat_id not in grouped:
            cat_id = "what"
        if val_clean in seen_per_cat[cat_id]:
            # Upgrade existing entry source if the duplicate is human-authored.
            if src == "human":
                for entry in grouped[cat_id]:
                    if entry["value"] == val_clean:
                        entry["source"] = "human"
            continue
        seen_per_cat[cat_id].add(val_clean)
        grouped[cat_id].append({"value": val_clean, "source": src})

    rows: list[JsonRecord] = []
    for cat in cats_doc["categories"]:
        cid = cat["id"]
        tags = grouped[cid]
        note = _quality_note(asset, latest, tags) if cid == "quality" else ""
        rows.append({
            "id": cid,
            "name": cat["name"],
            "readOnly": _cat_is_readonly(cat),
            "builtin": bool(cat.get("builtin", False)),
            "note": note,
            "tags": tags,
        })
    return rows


def _make_category_id(name: str, existing_ids: set[str]) -> str:
    digest = hashlib.sha256(name.casefold().encode("utf-8")).hexdigest()[:12]
    candidate = f"cat_{digest}"
    suffix = 2
    while candidate in existing_ids:
        candidate = f"cat_{digest}_{suffix}"
        suffix += 1
    return candidate


def _write_asset_version_tags(
    index: JsonRecord,
    asset: JsonRecord,
    new_tags: list[dict[str, str]],
    *,
    tag_edits: list[JsonRecord] | None = None,
    facts: str | None = None,
    facts_by: str | None = None,
    clear_facts_by: bool = False,
    public_status: str | None = None,
) -> JsonRecord:
    versions = deepcopy(asset["versions"])
    latest = versions[-1]
    latest["tags"] = new_tags
    if facts is not None:
        latest["facts"] = facts
    if clear_facts_by:
        latest.pop("factsBy", None)
    elif facts_by is not None:
        latest["factsBy"] = facts_by
    payload: JsonRecord = {
        **asset,
        "versions": versions,
        "tags": asset_library_index.normalize_values(t["value"] for t in new_tags),
    }
    if tag_edits is not None:
        payload["tagEdits"] = tag_edits
    if clear_facts_by:
        payload.pop("factsBy", None)
    elif facts_by is not None:
        payload["factsBy"] = facts_by
    if public_status is not None:
        payload["public_status"] = public_status
    updated_index, _ = asset_library_index.upsert_asset(index, payload)
    return updated_index


def _term_matches_text(term: str, corpus_norm: str, synonyms: dict[str, tuple[str, ...]]) -> bool:
    norm = text_search._normal(term.strip())
    if not norm:
        return False
    choices = synonyms.get(norm, (norm,))
    return any(choice and choice in corpus_norm for choice in choices)


def _apply_tag_additions_once(
    index: JsonRecord,
    additions_by_id: dict[str, list[dict[str, str]]],
) -> tuple[JsonRecord, int]:
    """Apply tag additions to many assets and rebuild/validate the index only once."""
    if not additions_by_id:
        return index, 0
    assets_list = list(index.get("assets") or [])
    changed_count = 0
    for idx_pos, asset in enumerate(assets_list):
        aid = asset.get("assetId") or asset.get("asset_id")
        add_rows = additions_by_id.get(aid)
        if not add_rows:
            continue
        updated = deepcopy(asset)
        latest = updated["versions"][-1]
        merged_tags = [*(latest.get("tags") or []), *add_rows]
        latest["tags"] = merged_tags
        updated["tags"] = asset_library_index.normalize_values(t["value"] for t in merged_tags)
        assets_list[idx_pos] = updated
        changed_count += 1
    if not changed_count:
        return index, 0
    rebuilt = asset_library_index._build_index(index, int(index["revision"]) + 1, assets_list)
    return rebuilt, changed_count


def _match_category_in_index(
    app: StudioApplication,
    category: JsonRecord,
    cats_doc: JsonRecord,
) -> tuple[int, int]:
    """Scan existing asset text for ``category['terms']`` and write ``source: 'program'``.

    Zero model calls. Never modifies human tags or re-adds human-removed values.
    Scans outside the index lock and rebuilds the index at most once.
    """
    idx_path = _index_path(app)
    if not idx_path.exists():
        return 0, 0
    synonyms = _synonyms_map()
    use_terms = _use_terms_set(synonyms)
    cat_id = category["id"]
    cat_name = category["name"]
    terms = list(category.get("terms") or [])

    # Phase 1: scan outside lock to keep write lock hold time minimal.
    snapshot = _read_index_strict(idx_path)
    candidates: dict[str, tuple[int, list[str]]] = {}
    for asset in snapshot.get("assets") or []:
        versions = asset.get("versions") or []
        if not versions:
            continue
        latest = versions[-1]
        existing_tags = list(latest.get("tags") or [])
        edits = _collect_tag_edits(asset, latest)
        removed_any = _removed_values(edits, category_id=cat_id, cats_doc=cats_doc)
        removed_global = _removed_values(edits)

        existing_in_cat = {
            str(t["value"]).strip()
            for t in existing_tags
            if isinstance(t, dict)
            and _map_tag_category_id(str(t.get("category") or "free"), str(t.get("value") or ""), cats_doc, use_terms) == cat_id
        }
        corpus_norm = text_search._normal(_asset_text_corpus(asset, latest))
        matched_terms: list[str] = []
        for term in terms:
            if term in existing_in_cat or term in removed_any or term in removed_global:
                continue
            if _term_matches_text(term, corpus_norm, synonyms):
                matched_terms.append(term)
                existing_in_cat.add(term)
        if matched_terms:
            aid = asset.get("assetId") or asset.get("asset_id")
            candidates[aid] = (int(latest["version"]), matched_terms)

    if not candidates:
        filled = 0
        unknown = 0
        for asset in snapshot.get("assets") or []:
            versions = asset.get("versions") or []
            if not versions:
                continue
            has_tag = any(
                isinstance(t, dict)
                and _map_tag_category_id(str(t.get("category") or "free"), str(t.get("value") or ""), cats_doc, use_terms) == cat_id
                for t in (versions[-1].get("tags") or [])
            )
            if has_tag:
                filled += 1
            else:
                unknown += 1
        return filled, unknown

    # Phase 2: lock, re-check removals against fresh state, and rebuild the index once.
    with asset_library_index._locked(idx_path):
        index = _read_index_strict(idx_path)
        additions_by_id: dict[str, list[dict[str, str]]] = {}
        filled = 0
        unknown = 0
        for asset in index.get("assets") or []:
            versions = asset.get("versions") or []
            if not versions:
                continue
            aid = asset.get("assetId") or asset.get("asset_id")
            latest = versions[-1]
            existing_tags = list(latest.get("tags") or [])
            existing_in_cat = {
                str(t["value"]).strip()
                for t in existing_tags
                if isinstance(t, dict)
                and _map_tag_category_id(str(t.get("category") or "free"), str(t.get("value") or ""), cats_doc, use_terms) == cat_id
            }
            cand = candidates.get(aid)
            if cand is not None:
                cand_ver, cand_terms = cand
                if int(latest["version"]) == cand_ver:
                    edits = _collect_tag_edits(asset, latest)
                    removed_any = _removed_values(edits, category_id=cat_id, cats_doc=cats_doc)
                    removed_global = _removed_values(edits)
                    added_here = [
                        {"category": cat_name, "value": term, "source": "program"}
                        for term in cand_terms
                        if term not in existing_in_cat and term not in removed_any and term not in removed_global
                    ]
                    if added_here:
                        additions_by_id[aid] = added_here
                        for row in added_here:
                            existing_in_cat.add(row["value"])
            if existing_in_cat:
                filled += 1
            else:
                unknown += 1

        if additions_by_id:
            rebuilt, _ = _apply_tag_additions_once(index, additions_by_id)
            asset_library_index._write(idx_path, rebuilt)
    return filled, unknown


def list_categories(app: StudioApplication) -> JsonRecord:
    """Return all tag categories (builtin + custom) with per-category asset counts."""
    cats_doc = _read_categories(app)
    _, index = _load_index_or_empty(app)
    synonyms = _synonyms_map()
    use_terms = _use_terms_set(synonyms)

    counts: dict[str, int] = {cat["id"]: 0 for cat in cats_doc["categories"]}
    for asset in index.get("assets") or []:
        versions = asset.get("versions") or []
        if not versions:
            continue
        latest = versions[-1]
        present_ids: set[str] = set()
        for raw_tag in latest.get("tags") or []:
            if isinstance(raw_tag, dict):
                val = raw_tag.get("value")
                if not isinstance(val, str) or not val.strip():
                    continue
                cid = _map_tag_category_id(str(raw_tag.get("category") or "free"), val, cats_doc, use_terms)
            elif isinstance(raw_tag, str) and raw_tag.strip():
                cid = _map_tag_category_id("free", raw_tag, cats_doc, use_terms)
            else:
                continue
            if cid in counts:
                present_ids.add(cid)
        for cid in present_ids:
            counts[cid] += 1

    categories_out = [
        {
            "id": cat["id"],
            "name": cat["name"],
            "terms": list(cat["terms"]),
            "builtin": bool(cat["builtin"]),
            "readOnly": _cat_is_readonly(cat),
            "count": counts[cat["id"]],
        }
        for cat in cats_doc["categories"]
    ]
    return {"categories": categories_out, "revision": int(cats_doc["revision"])}


def show_asset_tags(app: StudioApplication, asset_id: str) -> JsonRecord:
    """Read live tag rows for one asset directly from the index."""
    if not isinstance(asset_id, str) or not asset_id.strip():
        raise TagCategoryError(404, "asset_not_found", "没找到这份素材。")
    cats_doc = _read_categories(app)
    idx_path = _index_path(app)
    index = _read_index_strict(idx_path)
    asset = asset_library_index.get_asset(index, asset_id.strip())
    if asset is None:
        raise TagCategoryError(404, "asset_not_found", "没找到这份素材。")
    latest = asset["versions"][-1]
    use_terms = _use_terms_set(_synonyms_map())
    rows = _build_rows(asset, latest, cats_doc, use_terms)
    return {
        "assetId": asset["assetId"],
        "version": int(latest["version"]),
        "revision": _asset_revision(asset, latest),
        "facts": str(latest.get("facts") or ""),
        "factsBy": asset.get("factsBy") or latest.get("factsBy"),
        "rows": rows,
        "categoriesRevision": int(cats_doc["revision"]),
    }


def add_category(
    app: StudioApplication,
    name: str,
    terms: list[str] | tuple[str, ...],
    *,
    key: str | None = None,
) -> JsonRecord:
    """Create a tag category (or merge into existing same-name one) and backfill text."""
    cat_name = _validate_label_text(name, field_name="类别名")
    if not isinstance(terms, (list, tuple)):
        raise TagCategoryError(422, "invalid_label", "标签词格式不对。")
    clean_terms = list(dict.fromkeys(_validate_label_text(t, field_name="标签词") for t in terms))
    if len(clean_terms) > MAX_TERMS_PER_CATEGORY:
        raise TagCategoryError(422, "invalid_label", f"一类最多先加 {MAX_TERMS_PER_CATEGORY} 个词。")

    cat_path = _categories_path(app)
    keys_path = _add_keys_path(app)
    target_cat: JsonRecord
    new_rev: int

    with _locked(cat_path):
        if key:
            key_map = _read_json_dict(keys_path, default={})
            if key in key_map and isinstance(key_map[key], dict):
                return deepcopy(key_map[key])

        cats_doc = _read_categories(app)
        existing = _resolve_category(cats_doc, cat_name)
        if existing is not None:
            if _cat_is_readonly(existing):
                raise TagCategoryError(422, "invalid_label", f"「{existing['name']}」是程序量的，不能手加")
            merged_terms = list(dict.fromkeys([*existing["terms"], *clean_terms]))
            changed = merged_terms != existing["terms"]
            existing["terms"] = merged_terms
            if changed:
                cats_doc["revision"] = int(cats_doc["revision"]) + 1
                _write_categories(app, cats_doc)
            target_cat = deepcopy(existing)
        else:
            if len(cats_doc["categories"]) >= MAX_CATEGORIES:
                raise TagCategoryError(422, "invalid_label", f"最多建 {MAX_CATEGORIES} 类标签。")
            existing_ids = {c["id"] for c in cats_doc["categories"]}
            target_cat = {
                "id": _make_category_id(cat_name, existing_ids),
                "name": cat_name,
                "terms": clean_terms,
                "builtin": False,
            }
            cats_doc["categories"].append(target_cat)
            cats_doc["revision"] = int(cats_doc["revision"]) + 1
            _write_categories(app, cats_doc)
        new_rev = int(cats_doc["revision"])
        snapshot_doc = deepcopy(cats_doc)

    # Backfill outside category lock to avoid lock-order deadlocks with index lock.
    filled, unknown = _match_category_in_index(app, target_cat, snapshot_doc)
    result = {
        "categoryId": target_cat["id"],
        "name": target_cat["name"],
        "terms": list(target_cat["terms"]),
        "filled": filled,
        "unknown": unknown,
        "revision": new_rev,
    }
    if key:
        with _locked(cat_path):
            key_map = _read_json_dict(keys_path, default={})
            key_map.pop(key, None)
            key_map[key] = result
            key_map = _trim_dict_tail(key_map)
            write_json_atomic(keys_path, key_map, random_temp=True, fsync=True, allow_nan=False)
    return result


def edit_labels(
    app: StudioApplication,
    asset_id: str,
    *,
    version: int | None = None,
    expected_revision: int | None = None,
    changes: list[JsonRecord] | None = None,
    facts: str | None = None,
    key: str | None = None,
) -> JsonRecord:
    """Apply human label/facts edits atomically, recording source='human' and tagEdits."""
    if not isinstance(asset_id, str) or not asset_id.strip():
        raise TagCategoryError(404, "asset_not_found", "没找到这份素材。")
    aid = asset_id.strip()
    if changes is None:
        changes = []
    if not isinstance(changes, list):
        raise TagCategoryError(422, "invalid_label", "标签改动格式不对。")
    if facts is not None:
        if not isinstance(facts, str):
            raise TagCategoryError(422, "invalid_label", "描述格式不对。")
        if len(facts.strip()) > MAX_FACTS_LEN:
            raise TagCategoryError(422, "invalid_label", f"描述不能超过 {MAX_FACTS_LEN} 个字。")

    cats_doc = _read_categories(app)
    synonyms = _synonyms_map()
    use_terms = _use_terms_set(synonyms)

    normalized_changes: list[dict[str, str]] = []
    for item in changes:
        if not isinstance(item, dict):
            raise TagCategoryError(422, "invalid_label", "标签改动格式不对。")
        action = item.get("action")
        if action not in ("add", "remove"):
            raise TagCategoryError(422, "invalid_label", "只支持加上或去掉标签。")
        value = _validate_label_text(item.get("value"), field_name="标签")
        raw_cat = item.get("category")
        if not isinstance(raw_cat, str) or not raw_cat.strip():
            raise TagCategoryError(422, "invalid_label", "请先选这一行类别。")
        cat_clean = raw_cat.strip()
        if cat_clean == "free":
            target_cat = _resolve_category(cats_doc, "use" if text_search._normal(value) in use_terms else "what")
        else:
            target_cat = _resolve_category(cats_doc, cat_clean)
        if target_cat is None:
            raise TagCategoryError(404, "category_not_found", "没找到这一类标签。")
        if _cat_is_readonly(target_cat):
            raise TagCategoryError(422, "invalid_label", "「画质」是程序量的，不能手改。")
        normalized_changes.append({
            "categoryId": target_cat["id"],
            "categoryName": target_cat["name"],
            "value": value,
            "action": action,
        })

    idx_path = _index_path(app)
    journal_path = _save_journal_path(app)
    with asset_library_index._locked(idx_path):
        if key:
            journal = _read_json_dict(journal_path, default={"keys": {}, "undo": {}})
            keys_map = journal.get("keys") if isinstance(journal.get("keys"), dict) else {}
            if key in keys_map and isinstance(keys_map[key], dict):
                return deepcopy(keys_map[key])

        index = _read_index_strict(idx_path)
        asset = asset_library_index.get_asset(index, aid)
        if asset is None:
            raise TagCategoryError(404, "asset_not_found", "没找到这份素材。")
        latest = asset["versions"][-1]
        current_rev = _asset_revision(asset, latest)
        if expected_revision is not None:
            if isinstance(expected_revision, bool) or not isinstance(expected_revision, int):
                raise TagCategoryError(422, "invalid_label", "版本号不对。")
            if expected_revision != current_rev:
                raise TagCategoryError(409, "stale_revision", "这份刚被改过，填的先留着，刷新后再试。")
        if version is not None and int(version) != int(latest["version"]):
            raise TagCategoryError(409, "stale_revision", "这份刚换了新版本，刷新后再试。")

        before_tags = deepcopy(latest.get("tags") or [])
        before_edits = _collect_tag_edits(asset, latest)
        before_facts = str(latest.get("facts") or "")
        before_facts_by = asset.get("factsBy") or latest.get("factsBy")
        before_public = str(asset.get("public_status") or "还没定")

        working_tags = deepcopy(before_tags)
        working_edits = deepcopy(before_edits)
        new_public: str | None = None
        at = _now_iso()

        for ch in normalized_changes:
            cid = ch["categoryId"]
            cname = ch["categoryName"]
            val = ch["value"]
            action = ch["action"]
            if action == "add":
                existing_match = None
                for tag in working_tags:
                    if not isinstance(tag, dict):
                        continue
                    t_val = str(tag.get("value") or "").strip()
                    t_cid = _map_tag_category_id(str(tag.get("category") or "free"), t_val, cats_doc, use_terms)
                    if t_val == val and t_cid == cid:
                        existing_match = tag
                        break
                if existing_match is not None:
                    existing_match["source"] = "human"
                    existing_match["category"] = cname
                else:
                    working_tags.append({"category": cname, "value": val, "source": "human"})
                if cid == "public" and val in _PUBLIC_STATUS_VALUES:
                    new_public = val
            else:
                kept: list[JsonRecord] = []
                for tag in working_tags:
                    if not isinstance(tag, dict):
                        continue
                    t_val = str(tag.get("value") or "").strip()
                    t_cid = _map_tag_category_id(str(tag.get("category") or "free"), t_val, cats_doc, use_terms)
                    if t_val == val and t_cid == cid:
                        continue
                    kept.append(tag)
                working_tags = kept
                if cid == "public" and val == before_public and new_public is None:
                    new_public = "还没定"
            working_edits.append({"category": cname, "value": val, "action": action, "at": at})

        facts_to_write: str | None = None
        facts_by_to_write: str | None = None
        if facts is not None:
            facts_to_write = facts.strip()
            facts_by_to_write = "human"

        updated_index = _write_asset_version_tags(
            deepcopy(index),
            asset,
            working_tags,
            tag_edits=working_edits,
            facts=facts_to_write,
            facts_by=facts_by_to_write,
            public_status=new_public,
        )
        changed = updated_index["assets"] != index["assets"]
        if changed:
            asset_library_index._write(idx_path, updated_index)
            updated_asset = asset_library_index.get_asset(updated_index, aid)
            after_rev = _asset_revision(updated_asset, updated_asset["versions"][-1])
        else:
            after_rev = current_rev
            updated_asset = asset

        rows = _build_rows(updated_asset, updated_asset["versions"][-1], cats_doc, use_terms)
        undo_token = secrets.token_hex(16)
        snapshot = {
            "assetId": aid,
            "version": int(latest["version"]),
            "beforeRevision": current_rev,
            "afterRevision": after_rev,
            "tags": before_tags,
            "tagEdits": before_edits,
            "facts": before_facts,
            "factsBy": before_facts_by,
            "publicStatus": before_public,
        }
        result = {
            "assetId": aid,
            "version": int(latest["version"]),
            "rows": rows,
            "revision": after_rev,
            "undoToken": undo_token,
        }
        journal = _read_json_dict(journal_path, default={"keys": {}, "undo": {}})
        keys_map = journal.get("keys") if isinstance(journal.get("keys"), dict) else {}
        undo_map = journal.get("undo") if isinstance(journal.get("undo"), dict) else {}
        if key:
            keys_map.pop(key, None)
            keys_map[key] = result
        undo_map.pop(undo_token, None)
        undo_map[undo_token] = snapshot
        journal["keys"] = _trim_dict_tail(keys_map)
        journal["undo"] = _trim_dict_tail(undo_map)
        write_json_atomic(journal_path, journal, random_temp=True, fsync=True, allow_nan=False)
        return result


def _restore_tags_snapshot(
    app: StudioApplication,
    snapshot: JsonRecord,
    *,
    expected_revision: int | None = None,
) -> int:
    """Restore an asset's tags/tagEdits/facts exactly to a saved pre-edit snapshot."""
    aid = str(snapshot["assetId"])
    idx_path = _index_path(app)
    with asset_library_index._locked(idx_path):
        index = _read_index_strict(idx_path)
        asset = asset_library_index.get_asset(index, aid)
        if asset is None:
            raise TagCategoryError(404, "asset_not_found", "没找到这份素材。")
        current_rev = _asset_revision(asset, asset["versions"][-1])
        if expected_revision is not None and current_rev != int(expected_revision):
            raise TagCategoryError(409, "stale_revision", "标签后来又被改过，不能直接撤回。")
        updated_index = _write_asset_version_tags(
            deepcopy(index),
            asset,
            deepcopy(snapshot.get("tags") or []),
            tag_edits=deepcopy(snapshot.get("tagEdits") or []),
            facts=snapshot.get("facts") if "facts" in snapshot else None,
            facts_by=snapshot.get("factsBy") if snapshot.get("factsBy") is not None else None,
            clear_facts_by=("factsBy" in snapshot and snapshot.get("factsBy") is None),
            public_status=snapshot.get("publicStatus") if "publicStatus" in snapshot else None,
        )
        asset_library_index._write(idx_path, updated_index)
        restored_asset = asset_library_index.get_asset(updated_index, aid)
        return _asset_revision(restored_asset, restored_asset["versions"][-1])


def _get_undo_snapshot(app: StudioApplication, undo_token: str) -> JsonRecord | None:
    journal = _read_json_dict(_save_journal_path(app), default={"keys": {}, "undo": {}})
    undo_map = journal.get("undo") if isinstance(journal.get("undo"), dict) else {}
    snap = undo_map.get(undo_token)
    return deepcopy(snap) if isinstance(snap, dict) else None


def _told_target_for_asset(app: StudioApplication, asset_id: str) -> JsonRecord:
    """Build a fresh live told_sentence target for ``library/<assetId>``."""
    info = show_asset_tags(app, asset_id)
    flat_tags: list[str] = []
    cats_doc = _read_categories(app)
    known_tags: list[str] = []
    for cat in cats_doc["categories"]:
        if _cat_is_readonly(cat) or cat["id"] == "public":
            continue
        known_tags.extend(cat.get("terms") or [])
    for row in info["rows"]:
        if row["readOnly"] or row["id"] == "public":
            continue
        for tag in row["tags"]:
            val = tag["value"]
            if val not in flat_tags:
                flat_tags.append(val)
            if val not in known_tags:
                known_tags.append(val)
    return {
        "targetRef": f"library/{info['assetId']}",
        "scope": "tags",
        "revision": info["revision"],
        "fields": {
            "tags": {
                "key": "tags",
                "name": "标签",
                "kind": "tags",
                "value": flat_tags,
            }
        },
        "options": {"tags": list(dict.fromkeys(known_tags))},
        "by": {},
        "_libraryAssetId": info["assetId"],
        "_libraryVersion": info["version"],
    }


def _apply_told_tags(app: StudioApplication, asset_id: str, applied: list[JsonRecord], *, expected_revision: int) -> tuple[int, JsonRecord]:
    """Apply confirmed told_sentence tag edits via ``edit_labels``."""
    info = show_asset_tags(app, asset_id)
    cats_doc = _read_categories(app)
    use_terms = _use_terms_set(_synonyms_map())

    # Locate current editable tags and their categories.
    current_map: dict[str, str] = {}
    for row in info["rows"]:
        if row["readOnly"]:
            continue
        for t in row["tags"]:
            current_map.setdefault(t["value"], row["id"])

    changes: list[dict[str, str]] = []
    for item in applied:
        if item.get("key") != "tags":
            continue
        before = [str(v).strip() for v in (item.get("from") or []) if isinstance(v, str) and v.strip()]
        after = [str(v).strip() for v in (item.get("to") or []) if isinstance(v, str) and v.strip()]
        before_set = set(before)
        after_set = set(after)
        for val in after:
            if val not in before_set:
                cid = _guess_category_for_term(val, cats_doc, use_terms)
                changes.append({"category": cid, "value": val, "action": "add"})
        for val in before:
            if val not in after_set:
                cid = current_map.get(val) or _guess_category_for_term(val, cats_doc, use_terms)
                changes.append({"category": cid, "value": val, "action": "remove"})

    saved = edit_labels(
        app,
        asset_id,
        version=info["version"],
        expected_revision=expected_revision,
        changes=changes,
    )
    snap = _get_undo_snapshot(app, saved["undoToken"]) or {}
    snap["afterRevision"] = saved["revision"]
    return int(saved["revision"]), snap


def _guess_category_for_term(term: str, cats_doc: JsonRecord, use_terms: set[str]) -> str:
    clean = term.strip()
    for cat in cats_doc["categories"]:
        if _cat_is_readonly(cat):
            continue
        if clean in (cat.get("terms") or []):
            return cat["id"]
    if text_search._normal(clean) in use_terms:
        return "use"
    return "what"


def _progress_bucket_key(cat: JsonRecord) -> str:
    return stable_json_hash([cat["id"], sorted(cat.get("terms") or [])])


def _pending_for_fill(app: StudioApplication, category_id: str) -> tuple[JsonRecord, JsonRecord, list[JsonRecord], set[str], int]:
    cats_doc = _read_categories(app)
    cat = _resolve_category(cats_doc, category_id)
    if cat is None:
        raise TagCategoryError(404, "category_not_found", "没找到这一类标签。")
    if _cat_is_readonly(cat):
        raise TagCategoryError(422, "invalid_label", "「画质」是程序量的，不用 AI 补。")

    _, index = _load_index_or_empty(app)
    use_terms = _use_terms_set(_synonyms_map())
    progress_doc = _read_json_dict(_fill_progress_path(app), default={"done": {}})
    bucket_key = _progress_bucket_key(cat)
    done_ids = set(
        str(x) for x in ((progress_doc.get("done") or {}).get(bucket_key) or [])
        if isinstance(x, str)
    )

    pending: list[JsonRecord] = []
    unknown_total = 0
    for asset in index.get("assets") or []:
        versions = asset.get("versions") or []
        if not versions:
            continue
        aid = asset["assetId"]
        latest = versions[-1]
        has_cat_tag = any(
            isinstance(t, dict)
            and _map_tag_category_id(str(t.get("category") or "free"), str(t.get("value") or ""), cats_doc, use_terms) == cat["id"]
            for t in (latest.get("tags") or [])
        )
        if has_cat_tag:
            continue
        unknown_total += 1
        if aid in done_ids:
            continue
        corpus = _asset_text_corpus(asset, latest)
        if not corpus.strip():
            continue
        pending.append({
            "assetId": aid,
            "corpus": corpus,
            "version": int(latest["version"]),
        })
    return cats_doc, cat, pending, done_ids, unknown_total


def _text_model_via(model: TextModel) -> str:
    for attr in ("via", "label", "name"):
        val = getattr(model, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return "Codex"


def _load_fill_prompt() -> str:
    return PROMPT_TEMPLATE_PATH.read_text(encoding="utf-8")


def _invoke_text_model(model: TextModel, prompt: str, cat_name: str) -> JsonValue:
    try:
        return model(prompt=prompt, scope="tags.fill", text=cat_name)
    except TypeError:
        return model(prompt, "tags.fill", cat_name)


def _parse_fill_response(raw: JsonValue) -> list[JsonRecord] | None:
    """Parse model output strictly; return None when shape is not the agreed contract."""
    payload: JsonValue = raw
    if isinstance(raw, str):
        cleaned = raw.strip()
        fence = _FENCE_RE.match(cleaned)
        if fence:
            cleaned = fence.group(1).strip()
        try:
            payload = json.loads(cleaned)
        except json.JSONDecodeError:
            return None
    if not isinstance(payload, dict) or "items" not in payload:
        return None
    items = payload.get("items")
    if not isinstance(items, list):
        return None
    parsed: list[JsonRecord] = []
    for item in items:
        if not isinstance(item, dict):
            return None
        if not isinstance(item.get("编号"), str) or not isinstance(item.get("标签"), list):
            return None
        parsed.append(item)
    return parsed


def _quote_fill(app: StudioApplication, value: JsonRecord) -> JsonRecord | None:
    _, cat, pending, _, _ = _pending_for_fill(app, value.get("categoryId", ""))
    if not pending:
        return None
    model = getattr(app, "footage_text_model", None)
    if model is None:
        raise TagCategoryError(503, "model_unavailable", "还没配好文字模型。")
    batches = [pending[i:i + FILL_BATCH_SIZE] for i in range(0, len(pending), FILL_BATCH_SIZE)]
    return {
        "calls": len(batches),
        "cap": 0,
        "frames": 0,
        "via": _text_model_via(model),
        "billing": "quota",
        "targets": [cat["name"], *[p["assetId"] for p in pending[:10]]],
        "digest": stable_json_hash(["tags.fill", cat["id"], cat["terms"], [p["assetId"] for p in pending]]),
        "revision": int(_read_categories(app)["revision"]),
    }


def fill_category(
    app: StudioApplication,
    category_id: str,
    *,
    key: str | None = None,
    model: Callable[..., JsonValue] | None = None,
) -> JsonRecord:
    """Backfill unknown assets in batches of 40 with quote-grounded AI labels."""
    cats_doc, cat, pending, done_ids, unknown_total = _pending_for_fill(app, category_id)
    if not pending:
        return {
            "categoryId": cat["id"],
            "filled": 0,
            "unknown": unknown_total,
            "left": 0,
            "calls": 0,
            "revision": int(cats_doc["revision"]),
        }

    active_model = model if model is not None else getattr(app, "footage_text_model", None)
    if active_model is None:
        raise TagCategoryError(503, "model_unavailable", "还没配好文字模型。")

    bucket_key = _progress_bucket_key(cat)
    allowed_terms = set(cat.get("terms") or [])
    template = _load_fill_prompt()
    idx_path = _index_path(app)
    progress_path = _fill_progress_path(app)
    use_terms = _use_terms_set(_synonyms_map())
    batches = [pending[i:i + FILL_BATCH_SIZE] for i in range(0, len(pending), FILL_BATCH_SIZE)]

    total_filled = 0
    calls_made = 0
    for batch in batches:
        text_lines = [f"- 编号：{item['assetId']}\n  文字：{item['corpus']}" for item in batch]
        prompt = (
            template
            .replace("{{类名}}", cat["name"])
            .replace("{{词}}", "、".join(cat["terms"]) if cat["terms"] else "由你按文字起一个短词")
            .replace("{{文字}}", "\n".join(text_lines))
        )
        raw = _invoke_text_model(active_model, prompt, cat["name"])
        calls_made += 1
        items = _parse_fill_response(raw)
        if items is None:
            raise TagCategoryError(503, "tags_unreadable", "AI 这次回的读不懂，补好的都存下来了")
        by_id = {item["assetId"]: item for item in batch}
        accepted: dict[str, list[str]] = {}
        for entry in items:
            aid = entry.get("编号")
            quote = entry.get("引用")
            raw_labels = entry.get("标签")
            if not isinstance(aid, str) or aid not in by_id:
                continue
            if not isinstance(quote, str) or not quote.strip():
                continue
            if quote.strip() not in by_id[aid]["corpus"]:
                continue
            if not isinstance(raw_labels, list):
                continue
            chosen: list[str] = []
            for lbl in raw_labels:
                if not isinstance(lbl, str):
                    continue
                val = lbl.strip()
                if not val or len(val) > MAX_LABEL_LEN:
                    continue
                if allowed_terms and val not in allowed_terms:
                    continue
                if val not in chosen:
                    chosen.append(val)
            if chosen:
                accepted[aid] = chosen

        if accepted:
            with asset_library_index._locked(idx_path):
                index = _read_index_strict(idx_path)
                by_asset = {a["assetId"]: a for a in (index.get("assets") or [])}
                additions_by_id: dict[str, list[dict[str, str]]] = {}
                for aid, labels in accepted.items():
                    asset = by_asset.get(aid)
                    if asset is None:
                        continue
                    latest = asset["versions"][-1]
                    existing_tags = list(latest.get("tags") or [])
                    edits = _collect_tag_edits(asset, latest)
                    removed_cat = _removed_values(edits, category_id=cat["id"], cats_doc=cats_doc)
                    removed_global = _removed_values(edits)
                    existing_in_cat = {
                        str(t["value"]).strip()
                        for t in existing_tags
                        if isinstance(t, dict)
                        and _map_tag_category_id(str(t.get("category") or "free"), str(t.get("value") or ""), cats_doc, use_terms) == cat["id"]
                    }
                    # Respect human-tagged assets: never add AI tags over human tags in this category.
                    human_in_cat = any(
                        isinstance(t, dict)
                        and t.get("source") == "human"
                        and _map_tag_category_id(str(t.get("category") or "free"), str(t.get("value") or ""), cats_doc, use_terms) == cat["id"]
                        for t in existing_tags
                    )
                    if human_in_cat:
                        continue
                    add_rows = [
                        {"category": cat["name"], "value": val, "source": "ai"}
                        for val in labels
                        if val not in existing_in_cat and val not in removed_cat and val not in removed_global
                    ]
                    if add_rows:
                        additions_by_id[aid] = add_rows
                        total_filled += 1
                if additions_by_id:
                    rebuilt, _ = _apply_tag_additions_once(index, additions_by_id)
                    asset_library_index._write(idx_path, rebuilt)

        done_ids.update(item["assetId"] for item in batch)
        with _locked(progress_path):
            progress_doc = _read_json_dict(progress_path, default={"done": {}})
            progress_doc.setdefault("done", {})[bucket_key] = sorted(done_ids)
            write_json_atomic(progress_path, progress_doc, random_temp=True, fsync=True, allow_nan=False)

    _, _, remaining, _, unknown_after = _pending_for_fill(app, cat["id"])
    return {
        "categoryId": cat["id"],
        "filled": total_filled,
        "unknown": unknown_after,
        "left": len(remaining),
        "calls": calls_made,
        "revision": int(_read_categories(app)["revision"]),
    }


def _handle(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = getattr(ctx, "app", ctx)
    try:
        if op == "tags.list":
            data = list_categories(app)
        elif op == "tags.show":
            data = show_asset_tags(app, value["assetId"])
        elif op == "tags.add":
            data = add_category(app, value["name"], value["terms"], key=value.get("key"))
        elif op == "tags.save":
            data = edit_labels(
                app,
                value["assetId"],
                version=value.get("version"),
                expected_revision=value.get("revision"),
                changes=value.get("changes") or [],
                facts=value.get("facts"),
                key=value.get("key"),
            )
        else:
            return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
        return 200, {"ok": True, "data": data}
    except DeskError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有读写标签的权限。"}}
    except (OSError, ValueError, KeyError, TypeError):
        return 503, {"ok": False, "error": {"code": "tags_unreadable", "message": "标签没读到，原来的标签没有动。"}}


def _handle_fill(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    app = getattr(ctx, "app", ctx)
    try:
        data = fill_category(app, value["categoryId"], key=value.get("key"))
        return 200, {"ok": True, "data": data}
    except DeskError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有读写标签的权限。"}}
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, TimeoutError, ConnectionError):
        return 503, {"ok": False, "error": {"code": "tags_unreadable", "message": "AI 补到一半停下了，已补好的都存下来了。"}}


_handle_fill.quote = _quote_fill


def footage_bindings():
    """Yield (spec, handler) pairs for tags.list, tags.show, tags.add, tags.fill, tags.save."""
    text = {"type": "string", "minLength": 1, "maxLength": 256}
    integer = {"type": "integer", "minimum": 0}
    version_num = {"type": "integer", "minimum": 1}
    revision = {"type": ["integer", "string"]}
    key_prop = {"type": "string", "minLength": 1, "maxLength": 200}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def ok(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    errors_base = {code: failure for code in ("400", "403", "404", "409", "422", "428", "503")}

    yield {
        "op": "tags.list",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"key": key_prop, "revision": revision},
        },
        "responses": {"200": ok("categories", "revision"), **errors_base},
    }, _handle

    yield {
        "op": "tags.show",
        "authorization": "agent",
        "readOnly": True,
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["assetId"],
            "properties": {"assetId": text, "key": key_prop, "revision": revision},
        },
        "responses": {"200": ok("assetId", "version", "revision", "rows"), **errors_base},
    }, _handle

    yield {
        "op": "tags.add",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "terms"],
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 64},
                "terms": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 64}},
                "key": key_prop,
                "revision": revision,
            },
        },
        "responses": {"200": ok("categoryId", "filled", "unknown", "revision"), **errors_base},
    }, _handle

    yield {
        "op": "tags.fill",
        "authorization": "agent",
        "cost": True,
        "stoppable": False,
        "resumable": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["categoryId"],
            "properties": {
                "categoryId": text,
                "key": key_prop,
                "revision": revision,
            },
        },
        "responses": {"200": ok("categoryId", "filled", "unknown", "left", "calls", "revision"), **errors_base},
    }, _handle_fill

    change_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["category", "value", "action"],
        "properties": {
            "category": {"type": "string", "minLength": 1, "maxLength": 64},
            "value": {"type": "string", "minLength": 1, "maxLength": 64},
            "action": {"type": "string", "enum": ["add", "remove"]},
        },
    }
    yield {
        "op": "tags.save",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["assetId", "changes"],
            "properties": {
                "assetId": text,
                "version": version_num,
                "revision": integer,
                "changes": {"type": "array", "items": change_schema},
                "facts": {"type": "string", "maxLength": MAX_FACTS_LEN},
                "key": key_prop,
            },
        },
        "responses": {"200": ok("rows", "revision", "undoToken"), **errors_base},
    }, _handle


__all__ = [
    "BUILTIN_CATEGORIES",
    "PROMPT_TEMPLATE_PATH",
    "TagCategoryError",
    "add_category",
    "edit_labels",
    "fill_category",
    "footage_bindings",
    "list_categories",
    "show_asset_tags",
]

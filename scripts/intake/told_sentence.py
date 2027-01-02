#!/usr/bin/env python3
"""Read-only sentence parsing, guarded apply, and one-shot undo for footage plans.

Supports four canonical scopes:
- ``ask``  (also accepts legacy ``days`` / ``dates`` / ``batch``)
- ``put``  (batch routing / place / memo; requires explicit or carried-over batch)
- ``one``  (also accepts legacy ``item``)
- ``tags`` (add/remove tag tokens)

All writes use ``scripts.atomic_write.write_json_atomic`` and target plan metadata
only. Raw media files on disk are never touched.
"""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.routes import RequestContext
    from studio.server import StudioApplication


import argparse
from copy import deepcopy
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
    from scripts.intake import desk_naming
    from scripts.intake.desk_naming import DeskNamingRulesError, parse_cn_int
    from scripts.media import stable_json_hash
except ImportError:
    from atomic_write import write_json_atomic  # type: ignore
    from intake import desk_naming  # type: ignore
    from intake.desk_naming import DeskNamingRulesError, parse_cn_int  # type: ignore
    from media import stable_json_hash  # type: ignore

from studio.desk.sessions import DeskError, _locked

PROMPT_TEMPLATE_PATH = (
    Path(__file__).resolve().parents[1] / "prompt-templates" / "told-sentence-prompt.md"
)

CANONICAL_SCOPES = ("ask", "put", "one", "tags")
SCOPE_ALIASES = {
    "ask": "ask",
    "days": "ask",
    "dates": "ask",
    "batch": "ask",
    "put": "put",
    "one": "one",
    "item": "one",
    "tags": "tags",
}

_CLAUSE_SPLIT_RE = re.compile(r"[^，。；！,;\n]+")
_REST_OK_RE = re.compile(
    r"^(?:(?:其余|剩下|其他|别的?)的?)?都(?:对|行|可以|没错|按你的|按虚线的?|就这样|没问题)$"
)
_DATE_ANSWER_RE = re.compile(
    r"^(?:(?P<month>\d{1,2}|[一二三四五六七八九十]{1,2})\s*月\s*)?"
    r"(?P<day>\d{1,2}|[一二三四五六七八九十]{1,3})\s*(?:日|号)"
    r"(?:那天|这天)?(?:拍的)?\s*(?:就是|像是|应该是|其实是|是|在|去了?|改成|改为|：|:)\s*(?P<val>.+)$"
)
_REF_ANSWER_RE = re.compile(
    r"^(?P<ref>微信|截图|旧视频|视频)(?:的|那些|那几个|那批|这张|这几张)?"
    r"\s*(?:就是|应该是|是|在|都是|都在|拍于|改成|改为|：|:)\s*(?P<val>.+)$"
)
_NUM_ANSWER_RE = re.compile(
    r"^第?\s*(?P<num>\d+|[一二三四五六七八九十]{1,3})\s*(?:个|张|号|题)?"
    r"\s*(?:就是|像是|应该是|其实是|是|叫|改叫|改成|改为|在|：|:)\s*(?P<val>.+)$"
)
_TAG_OP_RE = re.compile(
    r"^(?:再)?(?P<op>加上|标上|打上|添加|加|去掉|不要|删掉|移除|减掉|取消)(?P<items>.+)$"
)
_PUT_TO_RE = re.compile(r"^(?:放进|放到|放在|归到|归档到|加到)(?P<val>.+)$")
_PUT_ARCHIVE_ONLY_RE = re.compile(r"^(?:只入库|只归档|不放进作品|先不放进作品|暂不归作品|仅入库)$")
_ONE_SCENE_RE = re.compile(r"^(?:放进|放到|放在|归到|换到|改成场景|场景(?:是|叫|改成|改为|：|:))\s*(?P<val>.+)$")
_CN_DATE_VAL_RE = re.compile(
    r"^(?:(?P<year>\d{4})\s*年\s*)?(?:(?P<month>\d{1,2}|[一二三四五六七八九十]{1,2})\s*月\s*)?"
    r"(?P<day>\d{1,2}|[一二三四五六七八九十]{1,3})\s*(?:日|号)(?:拍的?)?$"
)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
_TOKEN_RE = re.compile(r"^[a-f0-9]{32,64}$")

_REF_TYPE_MAP = {
    "微信": "wechat",
    "截图": "screenshot",
    "旧视频": "old_video",
    "视频": "old_video",
}
_BATCH_NOISE_TAIL = r"(?:那批|这批|那本|这本|那天拍的|那天|的)?"
_TAG_SPLIT_RE = re.compile(r"[、/]+|\s+")
_SAFE_TARGET_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}(?:/[A-Za-z0-9_.:-]{1,128})?$")
_CLEARABLE_SUBKEYS = frozenset({"date", "time", "seq"})


def normalize_scope(scope: str) -> str:
    if not isinstance(scope, str):
        raise DeskError(422, "invalid_scope", "不支持这个填表范围。")
    canonical = SCOPE_ALIASES.get(scope.strip().lower())
    if canonical is None:
        raise DeskError(422, "invalid_scope", "不支持这个填表范围。")
    return canonical


def _clean(value: str) -> str:
    return value.strip().strip("「」\"' ")


def _norm_date(value: str, default_month: int | None = None) -> str:
    cleaned = _clean(value)
    cleaned_no_tail = re.sub(r"\s*拍的?$", "", cleaned).strip()
    if _ISO_DATE_RE.match(cleaned_no_tail):
        return cleaned_no_tail
    match = _CN_DATE_VAL_RE.match(cleaned)
    if not match:
        return cleaned
    year = match.group("year")
    month = parse_cn_int(match.group("month")) if match.group("month") else default_month
    day = parse_cn_int(match.group("day"))
    if day is None:
        return cleaned
    if year and month:
        return f"{year} 年 {month} 月 {day} 日"
    if month:
        return f"{month} 月 {day} 日"
    return f"{day} 日"


def _norm_place(value: str) -> str:
    cleaned = _clean(value)
    if cleaned.startswith("在") and len(cleaned) > 1:
        cleaned = cleaned[1:].strip()
    if cleaned.endswith("拍的") and len(cleaned) > 2:
        cleaned = cleaned[:-2].strip()
    elif cleaned.endswith("拍") and len(cleaned) > 1:
        cleaned = cleaned[:-1].strip()
    return cleaned


def _norm_field_value(kind: str | None, value: str, *, default_month: int | None = None) -> str:
    if kind == "date":
        return _norm_date(value, default_month=default_month)
    if kind in ("place", "day"):
        return _norm_place(value)
    return _clean(value)


def _split_tags(raw: str) -> list[str]:
    cleaned = _clean(raw)
    cleaned = re.sub(r"(?:这些|这个)?标签$", "", cleaned).strip()
    parts = [re.sub(r"(?:这些|这个)?标签$", "", p).strip("「」\"' ") for p in _TAG_SPLIT_RE.split(cleaned)]
    return list(dict.fromkeys(p for p in parts if p))


def _pick_option(options: list[str], spoken: str) -> str | None:
    target = _clean(spoken)
    if not target or not options:
        return None
    for opt in options:
        if opt == target or opt.casefold() == target.casefold():
            return opt
    hits = [opt for opt in options if target in opt or opt in target]
    if hits:
        hits.sort(key=lambda s: (abs(len(s) - len(target)), len(s)))
        return hits[0]
    return None


def _same_value(a: JsonValue, b: JsonValue) -> bool:
    if isinstance(a, list) and isinstance(b, list):
        return a == b
    return str(a if a is not None else "").strip() == str(b if b is not None else "").strip()


def _store_root(state_dir: Path | str | None = None, ctx: RequestContext | None = None) -> Path:
    if state_dir is not None:
        return Path(state_dir)
    if ctx is not None:
        app_state = getattr(getattr(ctx, "app", None), "state_dir", None)
        if app_state is not None:
            return Path(app_state) / "told_sentence"
        session_fn = getattr(ctx, "approval_session", None)
        if callable(session_fn):
            session = session_fn()
            if session is not None and getattr(session, "state_dir", None) is not None:
                return Path(session.state_dir) / "told_sentence"
    from media_ops.scan_media_manifest import staging_root
    return staging_root() / "told_sentence"


def _validate_target_ref(target_ref: str) -> str:
    if not isinstance(target_ref, str) or not _SAFE_TARGET_RE.match(target_ref):
        raise DeskError(422, "invalid_target", "目标编号无效。")
    return target_ref


def _target_path(root: Path, target_ref: str) -> Path:
    digest = stable_json_hash(_validate_target_ref(target_ref))
    return root / f"told-{digest}.json"


def _undo_path(root: Path, token: str) -> Path:
    if not isinstance(token, str) or not _TOKEN_RE.match(token):
        raise DeskError(422, "invalid_undo_token", "撤回凭证无效。")
    return root / f"told-undo-{token}.json"


def _name_plan_path(plan_id: str) -> Path | None:
    if not _HEX64_RE.match(plan_id):
        return None
    from studio.inbox_manifest import _cache
    return _cache("names-" + plan_id + ".json")


def _read_json(path: Path) -> JsonRecord | None:
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file():
        raise DeskError(503, "plan_unreadable", "计划文件不可读。")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DeskError(503, "plan_unreadable", "计划文件不可读。") from exc
    if not isinstance(data, dict):
        raise DeskError(503, "plan_unreadable", "计划文件格式无效。")
    return data


def _adapt_name_plan(plan_id: str, plan: JsonRecord, scope: str) -> JsonRecord:
    """Read-only projection of an F02 names-<plan_id>.json into told_sentence shape."""
    fields: JsonRecord = {}
    by_map: dict[str, str] = {}
    if scope == "ask":
        for idx, entry in enumerate(plan.get("names", []), start=1):
            key = str(idx)
            value = entry.get("picture", "")
            fields[key] = {
                "key": key,
                "no": idx,
                "name": f"第 {idx} 个",
                "kind": "what",
                "value": value,
                "assetId": entry.get("assetId"),
            }
            manual_entry = (plan.get("manual") or {}).get(entry.get("assetId"), {})
            by_map[key] = "human" if "picture" in manual_entry else ("model" if plan.get("changedBy") == "model" else "metadata")
    elif scope == "put":
        bid = str(plan.get("batchId") or plan_id)
        fields[f"{bid}:place"] = {
            "key": f"{bid}:place",
            "name": "地点",
            "kind": "place",
            "value": plan.get("place", ""),
        }
        fields[f"{bid}:memo"] = {
            "key": f"{bid}:memo",
            "name": "备注",
            "kind": "memo",
            "value": plan.get("note", ""),
        }
        fields[f"{bid}:to"] = {
            "key": f"{bid}:to",
            "name": "去向",
            "kind": "to",
            "value": plan.get("scene", ""),
        }
        batches = [{
            "id": bid,
            "label": plan.get("place") or "当前批次",
            "aliases": [a for a in (plan.get("place"), bid) if a],
            "options": [],
        }]
        return {
            "targetRef": plan_id,
            "scope": scope,
            "revision": int(plan.get("revision", 0)),
            "fields": fields,
            "batches": batches,
            "options": {},
            "by": by_map,
            "memo": plan.get("note", ""),
            "_linkedNamePlan": plan_id,
        }
    elif scope == "one":
        entries = plan.get("names", [])
        first = entries[0] if entries else {}
        raw_date = str(first.get("date") or "")
        iso_date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}" if len(raw_date) == 8 and raw_date.isdigit() else raw_date
        fields["place"] = {"key": "place", "name": "地点", "kind": "place", "value": first.get("place", plan.get("place", ""))}
        fields["event"] = {"key": "event", "name": "事件", "kind": "event", "value": first.get("event", "")}
        fields["what"] = {"key": "what", "name": "画面", "kind": "what", "value": first.get("picture", "")}
        fields["date"] = {"key": "date", "name": "拍摄日期", "kind": "date", "value": iso_date}
        fields["time"] = {"key": "time", "name": "拍摄时间", "kind": "time", "value": str(first.get("time") or "")}
        fields["seq"] = {"key": "seq", "name": "序号", "kind": "seq", "value": first.get("manualSeq")}
        fields["scene"] = {"key": "scene", "name": "场景", "kind": "scene", "value": first.get("scene", plan.get("scene", ""))}
        fields["tags"] = {"key": "tags", "name": "标签", "kind": "tags", "value": list(first.get("tags", []))}
        fields["memo"] = {"key": "memo", "name": "备注", "kind": "memo", "value": plan.get("note", "")}
    else:  # tags
        fields["tags"] = {"key": "tags", "name": "标签", "kind": "tags", "value": list(plan.get("tags", []))}

    return {
        "targetRef": plan_id,
        "scope": scope,
        "revision": int(plan.get("revision", 0)),
        "fields": fields,
        "options": {},
        "by": by_map,
        "memo": plan.get("note", ""),
        "_linkedNamePlan": plan_id,
    }


def save_target(
    target_ref: str,
    data: JsonRecord,
    *,
    state_dir: Path | str | None = None,
    ctx: RequestContext | None = None,
) -> JsonRecord:
    """Persist a told_sentence target plan atomically (used by studio/tests)."""
    ref = _validate_target_ref(target_ref)
    root = _store_root(state_dir, ctx)
    path = _target_path(root, ref)
    record = deepcopy(data)
    record["targetRef"] = ref
    record.setdefault("revision", 0)
    record.setdefault("fields", {})
    record.setdefault("by", {})
    record.setdefault("options", {})
    write_json_atomic(path, record, random_temp=True, fsync=True, allow_nan=False)
    return deepcopy(record)


def _desk_has_state(plan_id: str) -> bool:
    if not _HEX64_RE.fullmatch(plan_id):
        return False
    from media_ops.scan_media_manifest import staging_root
    return (staging_root() / f"desk-state-{plan_id}.json").is_file()


def _try_load_desk_target(ref: str, canonical_scope: str, ctx: RequestContext | None) -> JsonRecord | None:
    """Resolve ask/put/one targets from the live inbox desk, and library/* tags from the index."""
    from types import SimpleNamespace
    if canonical_scope == "tags" and ref.startswith("library/"):
        asset_id = ref.split("/", 1)[1].strip()
        if not asset_id:
            return None
        app = getattr(ctx, "app", None)
        if app is None:
            return None
        try:
            from scripts.intake import tag_categories
        except ImportError:
            from intake import tag_categories  # type: ignore
        return tag_categories._told_target_for_asset(app, asset_id)
    if canonical_scope not in ("ask", "put", "one"):
        return None
    base_plan_id = ref.split("/", 1)[0]
    if not _HEX64_RE.fullmatch(base_plan_id):
        return None
    app = getattr(ctx, "app", None)
    use_desk = (app is not None) or ("/" in ref) or _desk_has_state(base_plan_id)
    if not use_desk:
        return None
    if app is None:
        app = SimpleNamespace(store=None, asset_index_path=None)
    from intake import inbox_desk
    return inbox_desk._told_target(app, canonical_scope, ref)


def load_target(
    target_ref: str,
    *,
    scope: str = "ask",
    state_dir: Path | str | None = None,
    ctx: RequestContext | None = None,
) -> JsonRecord | None:
    """Read target state without writing anything."""
    ref = _validate_target_ref(target_ref)
    canonical = normalize_scope(scope)
    if canonical == "tags" and ref.startswith("library/"):
        return _try_load_desk_target(ref, canonical, ctx)
    root = _store_root(state_dir, ctx)
    saved = _read_json(_target_path(root, ref))
    if saved is not None:
        return saved
    desk_target = _try_load_desk_target(ref, canonical, ctx)
    if desk_target is not None:
        return desk_target
    name_path = _name_plan_path(ref)
    if name_path is not None:
        plan = _read_json(name_path)
        if plan is not None:
            return _adapt_name_plan(ref, plan, canonical)
    return None


def _default_month(target: JsonRecord) -> int | None:
    month = target.get("month")
    if isinstance(month, int) and 1 <= month <= 12:
        return month
    for field in (target.get("fields") or {}).values():
        if isinstance(field, dict) and isinstance(field.get("month"), int) and 1 <= field["month"] <= 12:
            return field["month"]
    return None


def _infer_field_map(target: JsonRecord, scope: str) -> dict[str, JsonRecord]:
    raw_fields = target.get("fields") or {}
    out: dict[str, JsonRecord] = {}
    for key, val in raw_fields.items():
        if isinstance(val, dict):
            entry = dict(val)
            entry.setdefault("key", key)
            entry.setdefault("name", key)
            entry.setdefault("value", [] if entry.get("kind") == "tags" else "")
            out[key] = entry
        else:
            out[key] = {
                "key": key,
                "name": key,
                "kind": "tags" if isinstance(val, list) else None,
                "value": deepcopy(val),
            }
    if scope == "one":
        defaults = (
            ("place", "地点", "place", ""),
            ("event", "事件", "event", ""),
            ("what", "画面", "what", ""),
            ("date", "拍摄日期", "date", ""),
            ("time", "拍摄时间", "time", ""),
            ("seq", "序号", "seq", None),
            ("scene", "场景", "scene", ""),
            ("tags", "标签", "tags", []),
            ("memo", "备注", "memo", ""),
        )
        for key, name, kind, default_val in defaults:
            out.setdefault(key, {"key": key, "name": name, "kind": kind, "value": deepcopy(default_val)})
    elif scope == "tags":
        out.setdefault("tags", {"key": "tags", "name": "标签", "kind": "tags", "value": []})
    elif scope == "put":
        for batch in target.get("batches") or []:
            bid = str(batch["id"])
            label = str(batch.get("label") or bid)
            out.setdefault(f"{bid}:to", {"key": f"{bid}:to", "name": f"{label}去向", "kind": "to", "value": str(batch.get("to", ""))})
            out.setdefault(f"{bid}:place", {"key": f"{bid}:place", "name": f"{label}地点", "kind": "place", "value": str(batch.get("place", ""))})
            out.setdefault(f"{bid}:event", {"key": f"{bid}:event", "name": f"{label}事件", "kind": "event", "value": str(batch.get("event") or "")})
            out.setdefault(f"{bid}:date", {"key": f"{bid}:date", "name": f"{label}拍摄日期", "kind": "date", "value": str(batch.get("date") or "")})
            out.setdefault(f"{bid}:time", {"key": f"{bid}:time", "name": f"{label}拍摄时间", "kind": "time", "value": str(batch.get("time") or "")})
            out.setdefault(f"{bid}:seq", {"key": f"{bid}:seq", "name": f"{label}从几号排起", "kind": "seq", "value": batch.get("seqStart")})
            out.setdefault(f"{bid}:memo", {"key": f"{bid}:memo", "name": f"{label}备注", "kind": "memo", "value": str(batch.get("memo", ""))})
    return out


def _find_date_field(
    fields: dict[str, JsonRecord],
    month: int | None,
    day: int,
    default_month: int | None,
) -> JsonRecord | None:
    effective_month = month if month is not None else default_month
    for field in fields.values():
        f_day = field.get("day")
        f_month = field.get("month")
        if isinstance(f_day, int) and f_day == day:
            if month is None or f_month is None or f_month == month:
                return field
        date_str = str(field.get("date") or "")
        if date_str:
            m_iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", date_str)
            if m_iso:
                if int(m_iso.group(3)) == day and (effective_month is None or int(m_iso.group(2)) == effective_month):
                    return field
            m_cn = re.fullmatch(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", date_str)
            if m_cn:
                if int(m_cn.group(2)) == day and (effective_month is None or int(m_cn.group(1)) == effective_month):
                    return field
        if field.get("kind") == "day":
            name = str(field.get("name") or "")
            m_name = re.search(r"(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*[日号]", name)
            if m_name and int(m_name.group(2)) == day:
                nm = int(m_name.group(1)) if m_name.group(1) else None
                if effective_month is None or nm is None or nm == effective_month:
                    return field
    return None


def _find_ref_field(fields: dict[str, JsonRecord], ref_word: str) -> JsonRecord | None:
    ref_type = _REF_TYPE_MAP.get(ref_word)
    for field in fields.values():
        if ref_type and field.get("refType") == ref_type:
            return field
        aliases = field.get("aliases") or []
        if ref_word in aliases:
            return field
    for field in fields.values():
        label = str(field.get("name") or "")
        if ref_word in label:
            return field
    return None


def _find_num_field(fields: dict[str, JsonRecord], no: int) -> JsonRecord | None:
    key = str(no)
    if key in fields:
        return fields[key]
    for field in fields.values():
        if field.get("no") == no:
            return field
    return None


def _match_batch(clause: str, batches: list[JsonRecord]) -> tuple[JsonRecord | None, str]:
    """Locate a target batch inside a put clause and return (batch, remainder)."""
    candidates: list[tuple[int, JsonRecord, re.Match[str]]] = []
    for batch in batches:
        tokens: list[str] = []
        if batch.get("label"):
            tokens.append(str(batch["label"]))
        for alias in batch.get("aliases") or []:
            if alias:
                tokens.append(str(alias))
        day_val = batch.get("day")
        month_val = batch.get("month")
        if isinstance(day_val, int):
            if isinstance(month_val, int):
                tokens.append(rf"{month_val}\s*月\s*{day_val}\s*[日号]")
            tokens.append(rf"(?:\d{{1,2}}\s*月\s*)?{day_val}\s*[日号]")
        for tok in tokens:
            is_regex = "\\" in tok
            pat = tok if is_regex else re.escape(tok)
            regex = re.compile(rf"^(?:(?:\d{{1,2}}\s*月\s*)?){pat}{_BATCH_NOISE_TAIL}\s*(?:都|全部|也)?")
            match = regex.match(clause)
            if match:
                candidates.append((len(match.group(0)), batch, match))
    if not candidates:
        return None, clause
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, best_batch, best_match = candidates[0]
    remainder = clause[best_match.end():].strip()
    return best_batch, remainder


def _parse_ask_clause(
    clause: str,
    fields: dict[str, JsonRecord],
    default_month: int | None,
) -> tuple[JsonRecord | None, str | None]:
    if _REST_OK_RE.match(clause):
        return {"rest": "按虚线那个来"}, None

    # HARD DISTINCTION: check date ("9 日在..." / "5 月 9 号在...") BEFORE question number ("9 在...")!
    m_date = _DATE_ANSWER_RE.match(clause)
    if m_date:
        month = parse_cn_int(m_date.group("month")) if m_date.group("month") else None
        day = parse_cn_int(m_date.group("day"))
        if day is not None and 1 <= day <= 31:
            field = _find_date_field(fields, month, day, default_month)
            if field is None:
                shown_month = month if month is not None else default_month
                msg = f"没有 {shown_month} 月 {day} 日要说的" if shown_month else f"没有 {day} 日要说的"
                return None, msg
            val = _norm_field_value(field.get("kind") or "place", m_date.group("val"), default_month=default_month)
            return {field["key"]: val}, None

    m_ref = _REF_ANSWER_RE.match(clause)
    if m_ref:
        ref_word = m_ref.group("ref")
        field = _find_ref_field(fields, ref_word)
        if field is None:
            return None, f"没有「{ref_word}」对应的这一题"
        val = _norm_field_value(field.get("kind") or "date", m_ref.group("val"), default_month=default_month)
        return {field["key"]: val}, None

    m_num = _NUM_ANSWER_RE.match(clause)
    if m_num:
        no = parse_cn_int(m_num.group("num"))
        if no is None:
            return None, None
        field = _find_num_field(fields, no)
        if field is None:
            return None, f"没有第 {no} 个"
        val = _norm_field_value(field.get("kind"), m_num.group("val"), default_month=default_month)
        return {field["key"]: val}, None

    return None, None


def _parse_put_desk_only(
    remainder: str,
    batch: JsonRecord,
    options: JsonRecord,
) -> JsonRecord | None:
    """Match desk-specific put-only clauses (放进… / 只入库) before shared rules."""
    bid = str(batch["id"])
    batch_opts = list(batch.get("options") or options.get("projects") or [])
    m_to = _PUT_TO_RE.match(remainder)
    if m_to:
        raw_target = _clean(m_to.group("val"))
        picked = _pick_option(batch_opts, raw_target) or raw_target
        return {f"{bid}:to": picked}

    if _PUT_ARCHIVE_ONLY_RE.match(remainder):
        picked = next((o for o in batch_opts if "只入库" in o or "只归档" in o), "只入库，不放进作品")
        return {f"{bid}:to": picked}

    return None


def _apply_tag_op(current_tags: list[str], op_word: str, items_raw: str) -> list[str]:
    tokens = _split_tags(items_raw)
    if any(ch in op_word for ch in ("加", "标", "打", "添")):
        result = list(current_tags)
        for tok in tokens:
            if tok not in result:
                result.append(tok)
        return result
    remove_set = set(tokens)
    return [t for t in current_tags if t not in remove_set]


def _parse_one_desk_only(
    clause: str,
    fields: dict[str, JsonRecord],
    options: JsonRecord,
    now_fn: Callable[[str], JsonValue],
    *,
    rules: desk_naming.CompiledRules,
) -> JsonRecord | None:
    """Match desk-specific one-only clauses (场景 / 标签) before shared rules."""
    if desk_naming.is_explicit_non_fallback_clause(clause, rules=rules):
        return None

    m_scene = _ONE_SCENE_RE.match(clause)
    if m_scene:
        scene_opts = list(fields.get("scene", {}).get("options") or options.get("scenes") or [])
        raw_val = _clean(m_scene.group("val"))
        picked = _pick_option(scene_opts, raw_val) or raw_val
        return {"scene": picked}

    m_tag = _TAG_OP_RE.match(clause)
    if m_tag:
        current = now_fn("tags")
        base_tags = list(current) if isinstance(current, list) else []
        return {"tags": _apply_tag_op(base_tags, m_tag.group("op"), m_tag.group("items"))}

    return None


def _parse_tags_clause(
    clause: str,
    options: JsonRecord,
    now_fn: Callable[[str], JsonValue],
) -> tuple[JsonRecord | None, str | None]:
    m_tag = _TAG_OP_RE.match(clause)
    current = now_fn("tags")
    base_tags = list(current) if isinstance(current, list) else []
    if m_tag:
        return {"tags": _apply_tag_op(base_tags, m_tag.group("op"), m_tag.group("items"))}, None
    known_tags = list(options.get("tags") or [])
    picked = _pick_option(known_tags, clause)
    if picked is not None and picked == _clean(clause):
        if picked not in base_tags:
            return {"tags": [*base_tags, picked]}, None
        return {"tags": base_tags}, None
    return None, None


def _load_prompt_template() -> str:
    return PROMPT_TEMPLATE_PATH.read_text(encoding="utf-8")


def _build_model_prompt(
    scope: str,
    text: str,
    fields: dict[str, JsonRecord],
    options: JsonRecord,
    batches: list[JsonRecord],
) -> str:
    safe_fields = [
        {"key": k, "name": f.get("name", k), "kind": f.get("kind"), "value": f.get("value")}
        for k, f in fields.items()
    ]
    if scope == "ask":
        safe_fields.append({"key": "rest", "name": "其余没提到的", "kind": "fixed", "value": ""})
    safe_options = {
        k: v for k, v in options.items()
        if k in ("projects", "scenes", "places", "tags") and isinstance(v, list)
    }
    if batches:
        safe_options["batches"] = [
            {"id": b.get("id"), "label": b.get("label"), "aliases": b.get("aliases", [])}
            for b in batches
        ]
    template = _load_prompt_template()
    return (
        template
        .replace("{{SCOPE}}", scope)
        .replace("{{TEXT}}", text)
        .replace("{{FIELDS_JSON}}", json.dumps(safe_fields, ensure_ascii=False))
        .replace("{{OPTIONS_JSON}}", json.dumps(safe_options, ensure_ascii=False))
    )


def _call_text_model(
    model: Callable[..., JsonValue],
    scope: str,
    text: str,
    fields: dict[str, JsonRecord],
    options: JsonRecord,
    batches: list[JsonRecord],
) -> tuple[JsonRecord | None, list[str], str]:
    """Call an injected text model with safe prompt data only. Never raises."""
    prompt = _build_model_prompt(scope, text, fields, options, batches)
    try:
        raw = model(prompt=prompt, scope=scope, text=text)
    except (OSError, TimeoutError, ConnectionError, RuntimeError, ValueError, TypeError):
        return None, [], "unavailable"
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            return None, [], "error"
        try:
            payload = json.loads(cleaned)
        except json.JSONDecodeError:
            return None, [], "error"
    elif isinstance(raw, dict):
        payload = raw
    else:
        return None, [], "error"
    if not isinstance(payload, dict):
        return None, [], "error"
    updates: JsonRecord = {}
    allowed_keys = set(fields.keys()) | ({"rest"} if scope == "ask" else set())
    for item in payload.get("fields") or []:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        if not isinstance(key, str) or key not in allowed_keys:
            continue
        val = item.get("to")
        expected_kind = fields.get(key, {}).get("kind")
        if expected_kind == "tags":
            if isinstance(val, list) and all(isinstance(x, str) for x in val):
                updates[key] = list(dict.fromkeys(x.strip() for x in val if x.strip()))
        elif expected_kind in ("date", "time", "seq"):
            ok, normalized = desk_naming.validate_field(expected_kind, val)
            if ok:
                updates[key] = normalized
        elif isinstance(val, str):
            updates[key] = val.strip()
    extra_unheard = [
        str(x).strip() for x in (payload.get("unheard") or [])
        if isinstance(x, str) and x.strip()
    ]
    return updates, extra_unheard, "ok"


def _split_spans(text: str, split_re: re.Pattern[str]) -> list[tuple[str, int, int]]:
    out: list[tuple[str, int, int]] = []
    pos = 0
    for m in split_re.finditer(text):
        seg = text[pos:m.start()]
        stripped = seg.strip()
        if stripped:
            lead = seg.find(stripped)
            out.append((stripped, pos + lead, pos + lead + len(stripped)))
        pos = m.end()
    tail = text[pos:]
    stripped = tail.strip()
    if stripped:
        lead = tail.find(stripped)
        out.append((stripped, pos + lead, pos + lead + len(stripped)))
    return out


def _is_clearable_key(key: str) -> bool:
    sub = key.rsplit(":", 1)[-1]
    return sub in _CLEARABLE_SUBKEYS


def hear_sentence(
    scope: str,
    target_ref: str,
    text: str,
    revision: int | None = None,
    *,
    target: JsonRecord | None = None,
    text_model: Callable[..., JsonValue] | None = None,
    allow_model: bool = False,
    today: Any = None,
    state_dir: Path | str | None = None,
    ctx: RequestContext | None = None,
) -> JsonRecord:
    """Parse a spoken sentence into a read-only preview form. Zero disk writes."""
    canonical = normalize_scope(scope)
    ref = _validate_target_ref(target_ref)
    if not isinstance(text, str):
        raise DeskError(422, "nothing_heard", "没听到要改的内容，请先说一句。")

    shared_rules: desk_naming.CompiledRules | None = None
    if canonical in ("one", "put"):
        try:
            shared_rules = desk_naming.get_rules()
        except DeskNamingRulesError as exc:
            raise DeskError(503, exc.code, exc.message) from exc
        clauses = _split_spans(text, shared_rules.split_re)
    else:
        clauses = [(m.group(0).strip(), m.start(), m.end()) for m in _CLAUSE_SPLIT_RE.finditer(text)]
        clauses = [(c, s, e) for c, s, e in clauses if c]
    if not clauses:
        raise DeskError(422, "nothing_heard", "没听到要改的内容，请先说一句。")

    loaded = deepcopy(target) if target is not None else load_target(ref, scope=canonical, state_dir=state_dir, ctx=ctx)
    if loaded is None:
        raise DeskError(404, "target_missing", "没找到要修改的这一批，请刷新再试。")

    current_revision = int(loaded.get("revision", 0))
    if revision is not None and revision != current_revision:
        raise DeskError(409, "stale_revision", "内容刚被改过，请重新读取后再说。")

    fields = _infer_field_map(loaded, canonical)
    options = dict(loaded.get("options") or {})
    batches = list(loaded.get("batches") or [])
    default_month = _default_month(loaded)

    next_values: JsonRecord = {}
    value_meta: dict[str, JsonRecord] = {}
    conflicts: list[JsonRecord] = []
    unheard: list[str] = []
    leftover: list[tuple[int, str, tuple[int, int]]] = []
    matched_spans: list[list[int]] = []
    memo_parts: list[str] = []
    selected = loaded.get("selectedBatch")
    last_batch = next((b for b in batches if b["id"] == selected), None)
    if selected and last_batch is None:
        raise DeskError(404, "target_missing", "找不到这本相册。")
    memo_batch_keys: dict[int, str] = {}
    fallback_picture_candidates: dict[int, tuple[str, tuple[int, int], str]] = {}

    def now_fn(key: str) -> JsonValue:
        if key in next_values:
            return next_values[key]
        if key in fields:
            return fields[key]["value"]
        return ""

    def _record_updates(
        updates: JsonRecord,
        *,
        order: int,
        clause_text: str,
        span: tuple[int, int],
        is_fallback_memo: bool = False,
    ) -> None:
        if not is_fallback_memo:
            matched_spans.append([span[0], span[1]])
        for key, new_val in updates.items():
            if key in next_values and not _same_value(next_values[key], new_val):
                conflicts.append({"key": key, "previous": deepcopy(next_values[key]), "winner": deepcopy(new_val)})
            next_values[key] = new_val
            value_meta[key] = {
                "order": order,
                "source": "local",
                "clause": clause_text,
                "span": [span[0], span[1]],
                "isFallbackMemo": is_fallback_memo,
            }

    if canonical in ("ask", "tags"):
        for idx, (clause, start, end) in enumerate(clauses):
            if canonical == "ask":
                updates, miss = _parse_ask_clause(clause, fields, default_month)
            else:
                updates, miss = _parse_tags_clause(clause, options, now_fn)
            if miss:
                unheard.append(miss)
                continue
            if updates is None:
                leftover.append((idx, clause, (start, end)))
                continue
            _record_updates(updates, order=idx, clause_text=clause, span=(start, end))
    elif canonical == "one":
        assert shared_rules is not None
        shared_items: list[tuple[int, str, tuple[int, int]]] = []
        for idx, (clause, start, end) in enumerate(clauses):
            desk_updates = _parse_one_desk_only(clause, fields, options, now_fn, rules=shared_rules)
            if desk_updates is not None:
                _record_updates(desk_updates, order=idx, clause_text=clause, span=(start, end))
            else:
                shared_items.append((idx, clause, (start, end)))
        if shared_items:
            base_date = str(fields.get("date", {}).get("value") or "")
            shared_text = "，".join(c for _, c, _ in shared_items)
            parsed = desk_naming.parse_sentence(
                shared_text,
                today=today,
                base={"date": base_date} if base_date else {},
                rules=shared_rules,
            )
            fb_clauses = parsed["fallback_clauses"]
            fb_clause_texts = {fc["clause"] for fc in fb_clauses}
            span_by_clause = {c: (idx, (s, e)) for idx, c, (s, e) in shared_items}
            default_idx, default_span = shared_items[-1][0], shared_items[-1][2]

            for mc in parsed["matched_clauses"]:
                if mc["fallback"]:
                    continue
                c_idx, c_span = span_by_clause.get(mc["clause"], (default_idx, default_span))
                mapped = {("what" if k == "picture" else k): v for k, v in mc["set"].items()}
                _record_updates(mapped, order=c_idx, clause_text=mc["clause"], span=c_span)

            if fb_clauses:
                fb = fb_clauses[-1]
                fb_idx, fb_span = span_by_clause.get(fb["clause"], (default_idx, default_span))
                fb_val = fb["set"].get("picture")
                if isinstance(fb_val, str) and fb_val:
                    fallback_picture_candidates[fb_idx] = (fb["clause"], fb_span, fb_val)
                    leftover.append((fb_idx, fb["clause"], fb_span))

            for inv in parsed["invalid_clauses"]:
                unheard.append(inv)
            for extra in parsed["extra_fallback_clauses"]:
                if extra in fb_clause_texts:
                    continue
                e_idx, e_span = span_by_clause.get(extra, (default_idx, default_span))
                leftover.append((e_idx, extra, e_span))
    elif canonical == "put":
        assert shared_rules is not None
        shared_runs: list[tuple[JsonRecord, list[tuple[int, str, tuple[int, int]]]]] = []
        for idx, (clause, start, end) in enumerate(clauses):
            if selected:
                batch = last_batch
                remainder = clause
            else:
                batch, remainder = _match_batch(clause, batches) if batches else (None, clause)
                if batch is None:
                    if last_batch is None:
                        unheard.append(f"「{clause}」没说是哪一批")
                        continue
                    batch = last_batch
                    remainder = clause
                else:
                    last_batch = batch
            assert batch is not None
            if not remainder:
                unheard.append(f"「{clause}」没听懂要改什么")
                continue
            if not desk_naming.is_explicit_non_fallback_clause(remainder, rules=shared_rules):
                desk_updates = _parse_put_desk_only(remainder, batch, options)
                if desk_updates is not None:
                    _record_updates(desk_updates, order=idx, clause_text=clause, span=(start, end))
                    continue
            if shared_runs and str(shared_runs[-1][0]["id"]) == str(batch["id"]):
                shared_runs[-1][1].append((idx, remainder, (start, end)))
            else:
                shared_runs.append((batch, [(idx, remainder, (start, end))]))

        for batch, run_items in shared_runs:
            bid = str(batch["id"])
            base_date = str(batch.get("date") or fields.get(f"{bid}:date", {}).get("value") or "")
            run_text = "，".join(c for _, c, _ in run_items)
            parsed = desk_naming.parse_sentence(
                run_text,
                today=today,
                base={"date": base_date} if base_date else {},
                rules=shared_rules,
            )
            span_by_clause = {c: (idx, (s, e)) for idx, c, (s, e) in run_items}
            default_idx, default_span = run_items[-1][0], run_items[-1][2]

            for mc in parsed["matched_clauses"]:
                c_idx, c_span = span_by_clause.get(mc["clause"], (default_idx, default_span))
                if mc["fallback"]:
                    if selected:
                        leftover.append((c_idx, mc["clause"], c_span))
                    else:
                        memo_key = f"{bid}:memo"
                        current_memo = str(now_fn(memo_key) or "")
                        merged = "，".join(dict.fromkeys(p for p in (current_memo, mc["clause"]) if p))
                        _record_updates({memo_key: merged}, order=c_idx, clause_text=mc["clause"], span=c_span, is_fallback_memo=True)
                        memo_batch_keys[c_idx] = memo_key
                        leftover.append((c_idx, mc["clause"], c_span))
                    continue
                valid_put: JsonRecord = {}
                for k, v in mc["set"].items():
                    if k in ("place", "event", "date", "time", "seq"):
                        valid_put[f"{bid}:{k}"] = v
                    else:
                        unheard.append(mc["clause"])
                if valid_put:
                    _record_updates(valid_put, order=c_idx, clause_text=mc["clause"], span=c_span)

            for inv in parsed["invalid_clauses"]:
                unheard.append(inv)
            for extra in parsed["extra_fallback_clauses"]:
                e_idx, e_span = span_by_clause.get(extra, (default_idx, default_span))
                if selected:
                    leftover.append((e_idx, extra, e_span))
                else:
                    memo_key = f"{bid}:memo"
                    current_memo = str(now_fn(memo_key) or "")
                    merged = "，".join(dict.fromkeys(p for p in (current_memo, extra) if p))
                    _record_updates({memo_key: merged}, order=e_idx, clause_text=extra, span=e_span, is_fallback_memo=True)
                    memo_batch_keys[e_idx] = memo_key
                    leftover.append((e_idx, extra, e_span))

    model_calls = 0
    model_state = "not_called"
    needs_model = False
    reported_leftover: list[str] = []
    model = text_model if text_model is not None else getattr(getattr(ctx, "app", None), "footage_text_model", None)

    def _apply_fallback_picture(idx: int) -> bool:
        cand = fallback_picture_candidates.get(idx)
        if cand is None:
            return False
        clause_text, span, val = cand
        if "what" not in next_values:
            _record_updates({"what": val}, order=idx, clause_text=clause_text, span=span)
            return True
        return False

    if leftover:
        leftover_clauses = [c for _, c, _ in leftover]
        leftover_text = "，".join(leftover_clauses)
        if model is not None and allow_model:
            model_calls = 1
            model_updates, model_unheard, model_state = _call_text_model(
                model, canonical, leftover_text, fields, options, batches
            )
            if model_updates:
                last_order = leftover[-1][0]
                last_span = list(leftover[-1][2])
                for key, val in model_updates.items():
                    # Respect conflict rule: only apply if no later local clause already overwrote this key.
                    existing_meta = value_meta.get(key)
                    if existing_meta is not None and not existing_meta.get("isFallbackMemo") and existing_meta["order"] > last_order:
                        continue
                    next_values[key] = val
                    value_meta[key] = {
                        "order": last_order,
                        "source": "model",
                        "clause": leftover_text,
                        "span": last_span,
                        "isFallbackMemo": False,
                    }
                    matched_spans.append(last_span)
                # Drop tentative memo if the model understood the leftover phrase.
                for idx, _, _ in leftover:
                    memo_key = memo_batch_keys.get(idx)
                    if memo_key and value_meta.get(memo_key, {}).get("isFallbackMemo"):
                        next_values.pop(memo_key, None)
                        value_meta.pop(memo_key, None)
            if model_unheard:
                unheard.extend(model_unheard)
            elif not model_updates:
                for idx, clause, _ in leftover:
                    if idx in fallback_picture_candidates and _apply_fallback_picture(idx):
                        continue
                    if idx not in memo_batch_keys:
                        if canonical == "one" and not clause.startswith("在"):
                            memo_parts.append(clause)
                        else:
                            unheard.append(f"「{clause}」没听懂")
        else:
            if model is not None and not allow_model:
                needs_model = True
                reported_leftover = leftover_clauses
            for idx, clause, _ in leftover:
                if idx in fallback_picture_candidates and _apply_fallback_picture(idx):
                    continue
                if idx not in memo_batch_keys:
                    if canonical == "one" and not clause.startswith("在"):
                        memo_parts.append(clause)
                    else:
                        unheard.append(f"「{clause}」没听懂")

    if memo_parts and "memo" in fields:
        existing_memo = str(now_fn("memo") or "")
        joined = "，".join(dict.fromkeys([*([existing_memo] if existing_memo else []), *memo_parts]))
        next_values["memo"] = joined
        value_meta.setdefault("memo", {"order": len(clauses), "source": "local", "clause": "，".join(memo_parts), "span": list(leftover[0][2]), "isFallbackMemo": True})

    out_fields: list[JsonRecord] = []
    for key, new_val in next_values.items():
        if key == "rest":
            out_fields.append({
                "key": "rest",
                "name": "其余没提到的",
                "from": "",
                "to": new_val,
                "by": "ai",
                "fixed": True,
                "source": value_meta.get(key, {}).get("source", "local"),
                "clause": value_meta.get(key, {}).get("clause", ""),
                "span": value_meta.get(key, {}).get("span"),
            })
            continue
        meta = fields.get(key)
        if meta is None:
            continue
        old_val = meta.get("value")
        is_explicit_clear = new_val is None and _is_clearable_key(key)
        if not is_explicit_clear and _same_value(old_val, new_val):
            continue
        out_fields.append({
            "key": key,
            "name": meta.get("name", key),
            "from": deepcopy(old_val),
            "to": deepcopy(new_val),
            "by": "ai",
            "fixed": bool(meta.get("fixed", False)),
            "source": value_meta.get(key, {}).get("source", "local"),
            "clause": value_meta.get(key, {}).get("clause", ""),
            "span": value_meta.get(key, {}).get("span"),
        })

    result: JsonRecord = {
        "scope": canonical,
        "targetRef": ref,
        "fields": out_fields,
        "unheard": unheard,
        "revision": current_revision,
        "modelCalls": model_calls,
        "modelState": model_state,
        "needsModel": needs_model,
        "leftover": reported_leftover,
        "matchedSpans": matched_spans,
    }
    if conflicts:
        result["conflicts"] = conflicts
    if "memo" in next_values:
        result["memo"] = next_values["memo"]
    elif memo_batch_keys:
        for mk in memo_batch_keys.values():
            if mk in next_values:
                result["memo"] = next_values[mk]
                break
    return result


def _apply_to_linked_name_plan(
    plan_id: str,
    scope: str,
    updates: list[JsonRecord],
    *,
    expected_revision: int | None = None,
    undo_snapshot: JsonRecord | None = None,
    ctx: RequestContext | None = None,
) -> int | None:
    name_path = _name_plan_path(plan_id)
    if name_path is None:
        return None
    if undo_snapshot is not None:
        with _locked(name_path):
            write_json_atomic(name_path, undo_snapshot, random_temp=True, fsync=True, allow_nan=False)
        return int(undo_snapshot.get("revision", 0))

    plan = _read_json(name_path)
    if plan is None:
        return None
    before_rev = int(plan.get("revision", 0))
    names = plan.get("names") or []
    existing_manual = deepcopy(plan.get("manual") or {})
    place_arg: str | None = None
    note_arg: str | None = None
    scene_arg: str | None = None
    manual_edits: list[JsonRecord] = []
    has_rest = False
    rest_value: JsonValue = None
    tags_override: list[str] | None = None

    for item in updates:
        key, new_val = item["key"], item["to"]
        if key == "rest":
            has_rest = True
            rest_value = new_val
            continue
        if scope == "ask" and key.isdigit():
            idx = int(key) - 1
            if 0 <= idx < len(names):
                asset_id = names[idx]["assetId"]
                by_entry = dict(existing_manual.get(asset_id, {}).get("by") or {})
                by_entry["picture"] = "human"
                manual_edits.append({"assetId": asset_id, "picture": new_val, "by": by_entry})
        elif scope == "put":
            if key.endswith(":place"):
                place_arg = new_val
            elif key.endswith(":memo"):
                note_arg = new_val
            elif key.endswith(":to"):
                scene_arg = new_val
        elif scope == "one" and names:
            asset_id = names[0]["assetId"]
            by_entry = dict(existing_manual.get(asset_id, {}).get("by") or {})
            if key == "what":
                by_entry["picture"] = "human"
                manual_edits.append({"assetId": asset_id, "picture": new_val, "by": by_entry})
            elif key == "place":
                by_entry["place"] = "human"
                manual_edits.append({"assetId": asset_id, "place": new_val, "by": by_entry})
            elif key == "event":
                by_entry["event"] = "human"
                manual_edits.append({"assetId": asset_id, "event": new_val, "by": by_entry})
            elif key in ("date", "time", "seq"):
                by_entry[key] = "human"
                manual_edits.append({"assetId": asset_id, key: new_val, "by": by_entry})
            elif key == "scene":
                by_entry["scene"] = "human"
                manual_edits.append({"assetId": asset_id, "scene": new_val, "by": by_entry})
            elif key == "tags" and isinstance(new_val, list):
                by_entry["tags"] = "human"
                manual_edits.append({"assetId": asset_id, "tags": list(new_val), "by": by_entry})
            elif key == "memo":
                note_arg = new_val
        elif scope == "tags" and isinstance(new_val, list):
            tags_override = list(new_val)

    # Prefer F02's own draft_names renderer so names/uncertain/tags/revision stay consistent
    # and a subsequent draft_names() call is a true no-op instead of bumping revision again.
    scan_id = plan.get("scanId")
    if isinstance(scan_id, str) and _HEX64_RE.match(scan_id) and tags_override is None:
        from media_ops.rename_media_file import draft_names
        from studio.inbox_manifest import load_scan
        if load_scan(scan_id) is not None:
            rebuilt = draft_names(
                scan_id,
                place=place_arg,
                note=note_arg,
                scene=scene_arg,
                manual=manual_edits,
                batchId=plan.get("batchId"),
                planRevision=expected_revision if expected_revision is not None else before_rev,
                ctx=ctx,
            )
            after_rev = int(rebuilt.get("revision", before_rev))
            if has_rest:
                with _locked(name_path):
                    current = _read_json(name_path)
                    if current is not None:
                        current["rest"] = rest_value
                        current.setdefault("by", {})["rest"] = "human"
                        if after_rev == before_rev:
                            after_rev = before_rev + 1
                            current["revision"] = after_rev
                        write_json_atomic(name_path, current, random_temp=True, fsync=True, allow_nan=False)
            return after_rev

    with _locked(name_path):
        plan = _read_json(name_path)
        if plan is None:
            return None
        manual = deepcopy(plan.get("manual") or {})
        for edit in manual_edits:
            asset_id = edit["assetId"]
            entry = manual.setdefault(asset_id, {})
            entry.update({k: v for k, v in edit.items() if k != "assetId"})
        if place_arg is not None:
            plan["place"] = place_arg
        if note_arg is not None:
            plan["note"] = note_arg
        if scene_arg is not None:
            plan["scene"] = scene_arg
        if tags_override is not None:
            plan["tags"] = tags_override
        if has_rest:
            plan["rest"] = rest_value
            plan.setdefault("by", {})["rest"] = "human"
        plan["manual"] = manual
        plan["changedBy"] = "manual"
        plan["revision"] = int(plan.get("revision", 0)) + 1
        write_json_atomic(name_path, plan, random_temp=True, fsync=True, allow_nan=False)
        return int(plan["revision"])


def apply_sentence(
    scope: str,
    target_ref: str,
    fields: list[JsonRecord],
    expected_revision: int | None = None,
    *,
    revision: int | None = None,
    key: str | None = None,
    state_dir: Path | str | None = None,
    ctx: RequestContext | None = None,
) -> JsonRecord:
    """Commit confirmed fields atomically, marking every changed field by='human'."""
    canonical = normalize_scope(scope)
    ref = _validate_target_ref(target_ref)
    if not isinstance(fields, list):
        raise DeskError(422, "invalid_fields", "确认的内容格式不对。")

    wanted_rev = expected_revision if expected_revision is not None else revision
    if wanted_rev is None or isinstance(wanted_rev, bool) or not isinstance(wanted_rev, int):
        raise DeskError(422, "missing_revision", "缺少版本号，请重新读取后再确认。")

    root = _store_root(state_dir, ctx)
    target_path = _target_path(root, ref)
    with _locked(target_path):
        saved = None
        linked_plan_id: str | None = None
        linked_snapshot: JsonRecord | None = None
        desk_backed = False
        library_asset_id: str | None = None
        if canonical == "tags" and ref.startswith("library/"):
            desk_target = _try_load_desk_target(ref, canonical, ctx)
            if desk_target is not None:
                saved = desk_target
                library_asset_id = str(desk_target.get("_libraryAssetId") or ref.split("/", 1)[1])
        else:
            saved = _read_json(target_path)
        if saved is None:
            desk_target = _try_load_desk_target(ref, canonical, ctx)
            if desk_target is not None:
                saved = desk_target
                if library_asset_id is None and desk_target.get("_libraryAssetId"):
                    library_asset_id = str(desk_target["_libraryAssetId"])
                else:
                    desk_backed = True
            else:
                name_path = _name_plan_path(ref)
                if name_path is not None:
                    raw_name_plan = _read_json(name_path)
                    if raw_name_plan is not None:
                        linked_plan_id = ref
                        linked_snapshot = deepcopy(raw_name_plan)
                        saved = _adapt_name_plan(ref, raw_name_plan, canonical)
        if saved is None:
            raise DeskError(404, "target_missing", "没找到要修改的这一批，请刷新再试。")

        if key is not None and saved.get("lastApplyKey") == key and isinstance(saved.get("lastApplyResult"), dict):
            return deepcopy(saved["lastApplyResult"])

        before_revision = int(saved.get("revision", 0))
        if wanted_rev != before_revision:
            raise DeskError(409, "stale_revision", "内容刚被改过，请重新读取后再确认。")

        before_state = deepcopy(saved)
        field_map = _infer_field_map(saved, canonical)
        saved_fields = deepcopy(saved.get("fields") or {})
        by_map = deepcopy(saved.get("by") or {})
        applied: list[JsonRecord] = []

        for item in fields:
            if not isinstance(item, dict) or not isinstance(item.get("key"), str):
                raise DeskError(422, "invalid_fields", "确认的内容格式不对。")
            fkey = item["key"]
            new_val = item.get("to")
            if fkey == "rest":
                old_val = saved.get("rest", "")
                saved["rest"] = new_val
                by_map["rest"] = "human"
                applied.append({"key": "rest", "name": "其余没提到的", "from": old_val, "to": new_val, "by": "human"})
                continue
            if fkey not in field_map:
                raise DeskError(422, "unknown_field", f"没有「{fkey}」这一格。")
            meta = deepcopy(field_map[fkey])
            old_val = deepcopy(meta.get("value"))
            fkind = meta.get("kind")
            subkey = fkey.rsplit(":", 1)[-1]
            if fkind == "tags":
                if not isinstance(new_val, list) or not all(isinstance(x, str) for x in new_val):
                    raise DeskError(422, "invalid_fields", "标签格式不对。")
                new_val = list(dict.fromkeys(x.strip() for x in new_val if x.strip()))
            elif subkey in ("date", "time", "seq") and canonical in ("one", "put"):
                ok, normalized = desk_naming.validate_field(subkey, new_val)
                if not ok:
                    raise DeskError(422, "invalid_fields", str(normalized))
                new_val = normalized
            elif subkey in ("place", "event", "what") and canonical in ("one", "put"):
                if new_val is None:
                    new_val = ""
                elif isinstance(new_val, str):
                    if new_val.strip():
                        ok, normalized = desk_naming.validate_field(subkey, new_val)
                        if not ok:
                            raise DeskError(422, "invalid_fields", str(normalized))
                        new_val = normalized
                    else:
                        new_val = ""
                else:
                    raise DeskError(422, "invalid_fields", "确认的内容格式不对。")
            is_clear_action = new_val is None and subkey in _CLEARABLE_SUBKEYS and canonical in ("one", "put")
            if not is_clear_action and _same_value(old_val, new_val):
                continue
            meta["value"] = deepcopy(new_val)
            meta["by"] = "human"
            saved_fields[fkey] = meta
            by_map[fkey] = "human"
            if fkey == "memo" or fkey.endswith(":memo"):
                saved["memo"] = new_val
            if canonical == "put" and ":" in fkey:
                bid, sub = fkey.split(":", 1)
                for batch in saved.get("batches") or []:
                    if str(batch.get("id")) == bid:
                        batch[sub] = deepcopy(new_val)
            applied.append({
                "key": fkey,
                "name": meta.get("name", fkey),
                "from": old_val,
                "to": deepcopy(new_val),
                "by": "human",
            })

        if not applied:
            return {
                "scope": canonical,
                "targetRef": ref,
                "applied": [],
                "revision": before_revision,
                "undoToken": None,
            }

        after_revision = before_revision + 1
        undo_token = secrets.token_hex(16)
        saved["fields"] = saved_fields
        saved["by"] = by_map
        saved["revision"] = after_revision
        result = {
            "scope": canonical,
            "targetRef": ref,
            "applied": applied,
            "revision": after_revision,
            "undoToken": undo_token,
        }
        if key is not None:
            saved["lastApplyKey"] = key
            saved["lastApplyResult"] = deepcopy(result)

        undo_record = {
            "undoToken": undo_token,
            "scope": canonical,
            "targetRef": ref,
            "beforeRevision": before_revision,
            "afterRevision": after_revision,
            "beforeState": before_state,
            "applied": applied,
            "linkedPlanId": linked_plan_id,
            "linkedBefore": linked_snapshot,
            "deskBacked": desk_backed,
            "deskUndo": None,
            "libraryAssetId": library_asset_id,
            "libraryUndo": None,
            "undone": False,
        }
        if library_asset_id is not None:
            try:
                from scripts.intake import tag_categories
            except ImportError:
                from intake import tag_categories  # type: ignore
            app = getattr(ctx, "app", None)
            after_revision, lib_undo = tag_categories._apply_told_tags(
                app, library_asset_id, applied, expected_revision=before_revision
            )
            result["revision"] = after_revision
            undo_record["afterRevision"] = after_revision
            undo_record["libraryUndo"] = lib_undo
        elif desk_backed:
            from types import SimpleNamespace
            from intake import inbox_desk
            app = getattr(ctx, "app", None) or SimpleNamespace(store=None, asset_index_path=None)
            after_revision, desk_undo = inbox_desk._apply_told_fields(app, canonical, ref, applied)
            result["revision"] = after_revision
            undo_record["afterRevision"] = after_revision
            undo_record["deskUndo"] = desk_undo
        elif linked_plan_id is not None:
            linked_rev = _apply_to_linked_name_plan(
                linked_plan_id, canonical, applied, expected_revision=before_revision, ctx=ctx
            )
            if linked_rev is not None:
                after_revision = linked_rev
                result["revision"] = after_revision
                undo_record["afterRevision"] = after_revision
        write_json_atomic(_undo_path(root, undo_token), undo_record, random_temp=True, fsync=True, allow_nan=False)
        if not desk_backed and linked_plan_id is None and library_asset_id is None:
            write_json_atomic(target_path, saved, random_temp=True, fsync=True, allow_nan=False)
        return result


def undo_sentence(
    undo_token: str,
    *,
    state_dir: Path | str | None = None,
    ctx: RequestContext | None = None,
) -> JsonRecord:
    """Revert one confirmed apply_sentence transaction back to its exact prior state."""
    root = _store_root(state_dir, ctx)
    upath = _undo_path(root, undo_token)
    initial = _read_json(upath)
    if initial is None:
        raise DeskError(404, "undo_not_found", "找不到这次修改的撤回记录。")
    ref = _validate_target_ref(initial["targetRef"])
    target_path = _target_path(root, ref)
    with _locked(target_path):
        record = _read_json(upath)
        if record is None:
            raise DeskError(404, "undo_not_found", "找不到这次修改的撤回记录。")
        if record.get("undone"):
            raise DeskError(409, "undo_used", "这次修改已经撤回过了。")
        if record.get("libraryAssetId") and isinstance(record.get("libraryUndo"), dict):
            try:
                from scripts.intake import tag_categories
            except ImportError:
                from intake import tag_categories  # type: ignore
            app = getattr(ctx, "app", None)
            restored_rev = tag_categories._restore_tags_snapshot(
                app, record["libraryUndo"], expected_revision=record.get("afterRevision")
            )
            record["undone"] = True
            write_json_atomic(upath, record, random_temp=True, fsync=True, allow_nan=False)
            return {
                "scope": record["scope"],
                "targetRef": ref,
                "undone": [
                    {"key": item["key"], "name": item.get("name", item["key"]), "from": item["to"], "to": item["from"]}
                    for item in record["applied"]
                ],
                "revision": restored_rev,
                "undoToken": undo_token,
            }
        if record.get("deskBacked") and isinstance(record.get("deskUndo"), dict):
            from types import SimpleNamespace
            from intake import inbox_desk
            app = getattr(ctx, "app", None) or SimpleNamespace(store=None, asset_index_path=None)
            restored_rev = inbox_desk._restore_told_fields(app, record["deskUndo"])
            record["undone"] = True
            write_json_atomic(upath, record, random_temp=True, fsync=True, allow_nan=False)
            return {
                "scope": record["scope"],
                "targetRef": ref,
                "undone": [
                    {"key": item["key"], "name": item.get("name", item["key"]), "from": item["to"], "to": item["from"]}
                    for item in record["applied"]
                ],
                "revision": restored_rev,
                "undoToken": undo_token,
            }
        linked_plan_id = record.get("linkedPlanId")
        if linked_plan_id is not None:
            name_path = _name_plan_path(linked_plan_id)
            current_linked = _read_json(name_path) if name_path is not None else None
            if current_linked is None:
                raise DeskError(404, "target_missing", "没找到原来的计划。")
            if int(current_linked.get("revision", 0)) != int(record["afterRevision"]):
                raise DeskError(409, "stale_revision", "内容后来又被改过，不能直接撤回。")
            _apply_to_linked_name_plan(linked_plan_id, record["scope"], [], undo_snapshot=record["linkedBefore"])
        else:
            current = _read_json(target_path)
            if current is None:
                raise DeskError(404, "target_missing", "没找到原来的计划。")
            if int(current.get("revision", 0)) != int(record["afterRevision"]):
                raise DeskError(409, "stale_revision", "内容后来又被改过，不能直接撤回。")
            write_json_atomic(target_path, record["beforeState"], random_temp=True, fsync=True, allow_nan=False)

        record["undone"] = True
        write_json_atomic(upath, record, random_temp=True, fsync=True, allow_nan=False)
        return {
            "scope": record["scope"],
            "targetRef": ref,
            "undone": [
                {"key": item["key"], "name": item.get("name", item["key"]), "from": item["to"], "to": item["from"]}
                for item in record["applied"]
            ],
            "revision": int(record["beforeRevision"]),
            "undoToken": undo_token,
        }


def _handle_op(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    try:
        if op == "footage.tell":
            data = hear_sentence(
                value["scope"],
                value["targetRef"],
                value["text"],
                revision=value.get("revision"),
                allow_model=bool(value.get("allowModel", False)),
                ctx=ctx,
            )
        elif op == "footage.tell.apply":
            data = apply_sentence(
                value["scope"],
                value["targetRef"],
                value["fields"],
                expected_revision=value.get("expectedRevision"),
                revision=value.get("revision"),
                key=value.get("key"),
                ctx=ctx,
            )
        elif op == "footage.tell.undo":
            data = undo_sentence(value["undoToken"], ctx=ctx)
        else:
            return 404, {"ok": False, "error": {"code": "route_not_found", "message": "接口不存在"}}
        return 200, {"ok": True, "data": data}
    except DeskNamingRulesError as exc:
        return 503, {"ok": False, "error": {"code": exc.code, "message": exc.message}}
    except DeskError as exc:
        return exc.status, {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
    except PermissionError:
        return 403, {"ok": False, "error": {"code": "folder_denied", "message": "没有读取计划的权限。"}}
    except (OSError, ValueError, KeyError, TypeError):
        return 503, {"ok": False, "error": {"code": "tell_unavailable", "message": "暂时没读懂这句话，原来的内容没有动。"}}


def _quote_tell(app: StudioApplication, value: JsonRecord) -> JsonRecord | None:
    if not value.get("allowModel"):
        return None
    from types import SimpleNamespace
    from scripts.media import stable_json_hash

    sd = getattr(getattr(app, "store", None), "state_dir", None)
    if sd is None:
        sd = getattr(app, "state_dir", None)
    told_dir = (Path(sd) / "told_sentence") if sd is not None else None
    try:
        preview = hear_sentence(
            value["scope"],
            value["targetRef"],
            value["text"],
            revision=value.get("revision"),
            allow_model=False,
            state_dir=told_dir,
            ctx=SimpleNamespace(app=app),
        )
    except DeskError:
        return None
    if not preview.get("needsModel"):
        return None
    model = getattr(app, "footage_text_model", None)
    if model is None:
        return None
    via = getattr(model, "via", None) or getattr(model, "label", None) or getattr(model, "name", None) or "文字模型"
    raw_cap = getattr(model, "cap", None)
    cap = raw_cap if isinstance(raw_cap, (int, float)) and not isinstance(raw_cap, bool) and raw_cap > 0 else None
    return {
        "calls": 1,
        "cap": cap,
        "via": str(via),
        "targets": [value["scope"], value["targetRef"]],
        "digest": stable_json_hash([
            "footage.tell",
            value["scope"],
            value["targetRef"],
            value["text"],
            preview.get("leftover") or [],
            preview.get("revision"),
        ]),
        "revision": preview.get("revision", 0),
    }


def _handle_tell(ctx: RequestContext, op: str, value: JsonRecord) -> tuple[int, JsonRecord]:
    return _handle_op(ctx, op, value)


_handle_tell.quote = _quote_tell


def footage_bindings():
    """Yield (spec, handler) pairs for footage.tell, footage.tell.apply, and footage.tell.undo."""
    text = {"type": "string", "minLength": 1, "maxLength": 2000}
    target_ref = {"type": "string", "minLength": 1, "maxLength": 256}
    scope = {"type": "string", "enum": ["ask", "put", "one", "tags", "days", "dates", "batch", "item"]}
    integer = {"type": "integer", "minimum": 0}
    failure = {"type": "object", "required": ["ok", "error"], "properties": {"ok": {"const": False}}}

    def success(*names: str) -> JsonRecord:
        return {
            "type": "object",
            "required": ["ok", "data"],
            "properties": {"ok": {"const": True}, "data": {"type": "object", "required": list(names)}},
        }

    error_codes = {code: failure for code in ("400", "403", "404", "409", "422", "503")}
    tell_spec = {
        "op": "footage.tell",
        "authorization": "agent",
        "cost": True,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "required": ["scope", "targetRef", "text"],
            "additionalProperties": False,
            "properties": {
                "scope": scope,
                "targetRef": target_ref,
                "text": text,
                "revision": integer,
                "allowModel": {"type": "boolean"},
                "key": {"type": "string", "maxLength": 128},
            },
        },
        "responses": {"200": success("fields", "unheard", "revision", "needsModel", "leftover"), "428": failure, **error_codes},
    }
    apply_field = {
        "type": "object",
        "required": ["key", "to"],
        "additionalProperties": False,
        "properties": {
            "key": {"type": "string", "minLength": 1, "maxLength": 128},
            "to": {},
            "by": {"type": "string", "enum": ["ai", "human"]},
        },
    }
    apply_spec = {
        "op": "footage.tell.apply",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "required": ["scope", "targetRef", "fields", "expectedRevision"],
            "additionalProperties": False,
            "properties": {
                "scope": scope,
                "targetRef": target_ref,
                "fields": {"type": "array", "items": apply_field},
                "expectedRevision": integer,
                "revision": integer,
                "key": {"type": "string", "maxLength": 128},
            },
        },
        "responses": {"200": success("applied", "revision", "undoToken"), **error_codes},
    }
    undo_spec = {
        "op": "footage.tell.undo",
        "authorization": "agent",
        "cost": False,
        "stoppable": False,
        "resumable": False,
        "parameters": {
            "type": "object",
            "required": ["undoToken"],
            "additionalProperties": False,
            "properties": {
                "undoToken": {"type": "string", "minLength": 32, "maxLength": 64},
                "key": {"type": "string", "maxLength": 128},
                "revision": integer,
            },
        },
        "responses": {"200": success("undone", "revision"), **error_codes},
    }
    yield tell_spec, _handle_tell
    yield apply_spec, _handle_op
    yield undo_spec, _handle_op


def main(argv: list[str] | None = None) -> int:
    """CLI entry matching ``desk footage tell <target> "<sentence>" [--yes]``."""
    args = list(sys.argv[1:] if argv is None else argv)
    # Strip optional leading "desk footage tell" or "footage tell" or "tell"
    for prefix in (["desk", "footage", "tell"], ["footage", "tell"], ["tell"]):
        if args[:len(prefix)] == prefix:
            args = args[len(prefix):]
            break

    parser = argparse.ArgumentParser(prog="desk footage tell", description="说一句填表（加 --yes 才确认写入计划）")
    parser.add_argument("target", help="目标批次或问题单编号")
    parser.add_argument("text", help="要说的话")
    parser.add_argument("--scope", default="ask", choices=["ask", "put", "one", "tags", "days", "dates", "batch", "item"])
    parser.add_argument("--revision", type=int, default=None)
    parser.add_argument("--ai", action="store_true", help="允许把没听懂的半句交给文字模型（会花一点钱）")
    parser.add_argument("--yes", action="store_true", help="确认把填好的表单写入计划")
    parsed = parser.parse_args(args)

    try:
        preview = hear_sentence(
            parsed.scope,
            parsed.target,
            parsed.text,
            revision=parsed.revision,
            allow_model=parsed.ai,
        )
        if parsed.yes:
            applied = apply_sentence(
                parsed.scope,
                parsed.target,
                [{"key": f["key"], "to": f["to"], "by": "human"} for f in preview["fields"]],
                expected_revision=preview["revision"],
            )
            payload = {"ok": True, "preview": preview, "applied": applied}
        else:
            payload = {"ok": True, "preview": preview}
        if not parsed.ai:
            unresolved = preview.get("leftover") or preview.get("unheard") or []
            if unresolved:
                payload["hint"] = f"没听懂：{'、'.join(unresolved)}。加 --ai 让模型听，会花一点钱"
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    except DeskError as exc:
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": str(exc)}}, ensure_ascii=False))
        return 2


__all__ = [
    "CANONICAL_SCOPES",
    "PROMPT_TEMPLATE_PATH",
    "apply_sentence",
    "footage_bindings",
    "hear_sentence",
    "load_target",
    "main",
    "normalize_scope",
    "parse_cn_int",
    "save_target",
    "undo_sentence",
]


if __name__ == "__main__":
    raise SystemExit(main())

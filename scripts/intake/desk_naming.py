#!/usr/bin/env python3
"""Shared desk-naming rule interpreter and field validator backed by desk_naming_rules.json."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping

_SCRIPTS_ROOT = str(Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT not in sys.path:
    sys.path.insert(0, _SCRIPTS_ROOT)

try:
    from scripts.intake import phone_pack as _phone_pack
except ImportError:
    from intake import phone_pack as _phone_pack  # type: ignore

EXPECTED_SCHEMA_VERSION = "desk-naming-v1"
DEFAULT_RULES_PATH = Path(__file__).resolve().with_name("desk_naming_rules.json")

_CN_DIGIT = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}

_FORBIDDEN_NAME_CHARS = ("<", ">", "/", "\\")
_PLACEHOLDER_RE = re.compile(r"\$(\d+)")
_ISO_DATE_STRICT_RE = re.compile(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})$")
_TIME_STRICT_RE = re.compile(r"^([0-9]{2}):([0-9]{2})$")


class DeskNamingRulesError(RuntimeError):
    """Raised when desk_naming_rules.json is missing, unreadable, invalid, or wrong schemaVersion."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class CompiledExtract:
    id: str
    to: str
    regex: re.Pattern[str]


@dataclass(frozen=True)
class CompiledClause:
    id: str
    regex: re.Pattern[str]
    set_map: dict[str, str | None]
    fallback: bool


@dataclass(frozen=True)
class CompiledRules:
    path: Path
    schema_version: str
    fields: dict[str, dict[str, Any]]
    file_name: dict[str, Any]
    dest: dict[str, str]
    dest_by_tier: dict[str, dict[str, str]]
    split_re: re.Pattern[str]
    noise_re: re.Pattern[str]
    trim_value_re: re.Pattern[str]
    extracts: tuple[CompiledExtract, ...]
    clauses: tuple[CompiledClause, ...]


_RULES_CACHE: dict[Path, tuple[tuple[int, int], CompiledRules]] = {}


def parse_cn_int(token: str) -> int | None:
    """Parse ASCII digits or Chinese numerals (1..99, incl. 一到十, 两)."""
    text = token.strip()
    if not text:
        return None
    if text.isdigit():
        value = int(text)
        return value if value >= 1 else None
    if text == "十":
        return 10
    if "十" in text:
        left, _, right = text.partition("十")
        if left and left not in _CN_DIGIT:
            return None
        if right and right not in _CN_DIGIT:
            return None
        tens = _CN_DIGIT[left] if left else 1
        ones = _CN_DIGIT[right] if right else 0
        value = tens * 10 + ones
        return value if value >= 1 else None
    if len(text) == 1 and text in _CN_DIGIT:
        value = _CN_DIGIT[text]
        return value if value >= 1 else None
    return None


def _parse_num_allow_zero(token: str) -> int | None:
    text = token.strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if text in ("零", "〇"):
        return 0
    return parse_cn_int(text)


def _expand_tokens(pattern: str, tokens: Mapping[str, str]) -> str:
    expanded = pattern
    for key, expr in tokens.items():
        expanded = expanded.replace("{" + key + "}", expr)
    return expanded


def load_rules(path: Path | str | None = None) -> CompiledRules:
    """Load, verify schemaVersion, and compile desk_naming_rules.json. Never falls back."""
    target = Path(path) if path is not None else DEFAULT_RULES_PATH
    if not target.exists() and not target.is_symlink():
        raise DeskNamingRulesError("rules_missing", f"拆句规则文件不存在：{target.name}")
    if target.is_symlink() or not target.is_file():
        raise DeskNamingRulesError("rules_unreadable", f"拆句规则文件不可读：{target.name}")
    try:
        st = target.stat()
    except OSError as exc:
        raise DeskNamingRulesError("rules_unreadable", f"拆句规则文件读不到：{target.name}") from exc

    resolved = target.resolve()
    stamp = (st.st_mtime_ns, st.st_size)
    cached = _RULES_CACHE.get(resolved)
    if cached is not None and cached[0] == stamp:
        return cached[1]

    try:
        raw_text = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise DeskNamingRulesError("rules_unreadable", f"拆句规则文件读不到：{target.name}") from exc

    try:
        doc = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise DeskNamingRulesError("rules_invalid", f"拆句规则文件损坏，无法解析：{exc.msg}") from exc

    if not isinstance(doc, dict):
        raise DeskNamingRulesError("rules_invalid", "拆句规则文件格式无效，顶层必须是对象。")

    version = doc.get("schemaVersion")
    if version != EXPECTED_SCHEMA_VERSION:
        raise DeskNamingRulesError(
            "rules_version_mismatch",
            f"拆句规则版本不匹配：需要 {EXPECTED_SCHEMA_VERSION}，实际是 {version!r}。",
        )

    tokens = doc.get("tokens")
    raw_fields = doc.get("fields")
    raw_extracts = doc.get("extract")
    raw_clauses = doc.get("clause")
    raw_split = doc.get("split")
    raw_noise = doc.get("noise")
    raw_trim = doc.get("trimValue")
    if (
        not isinstance(tokens, dict)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in tokens.items())
        or not isinstance(raw_fields, list)
        or not raw_fields
        or not isinstance(raw_extracts, list)
        or not isinstance(raw_clauses, list)
        or not raw_clauses
        or not isinstance(raw_split, str)
        or not isinstance(raw_noise, str)
        or not isinstance(raw_trim, str)
    ):
        raise DeskNamingRulesError("rules_invalid", "拆句规则文件缺少必需字段或字段类型无效。")

    fields_map: dict[str, dict[str, Any]] = {}
    for item in raw_fields:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str):
            raise DeskNamingRulesError("rules_invalid", "拆句规则 fields 条目格式无效。")
        fields_map[item["key"]] = dict(item)

    try:
        split_re = re.compile(_expand_tokens(raw_split, tokens))
        noise_re = re.compile(_expand_tokens(raw_noise, tokens))
        trim_value_re = re.compile(_expand_tokens(raw_trim, tokens))

        compiled_extracts: list[CompiledExtract] = []
        for ex in raw_extracts:
            if (
                not isinstance(ex, dict)
                or not isinstance(ex.get("id"), str)
                or not isinstance(ex.get("pattern"), str)
                or not isinstance(ex.get("to"), str)
            ):
                raise DeskNamingRulesError("rules_invalid", "拆句规则 extract 条目格式无效。")
            compiled_extracts.append(
                CompiledExtract(
                    id=ex["id"],
                    to=ex["to"],
                    regex=re.compile(_expand_tokens(ex["pattern"], tokens)),
                )
            )

        compiled_clauses: list[CompiledClause] = []
        for cl in raw_clauses:
            if (
                not isinstance(cl, dict)
                or not isinstance(cl.get("id"), str)
                or not isinstance(cl.get("pattern"), str)
                or not isinstance(cl.get("set"), dict)
            ):
                raise DeskNamingRulesError("rules_invalid", "拆句规则 clause 条目格式无效。")
            set_map: dict[str, str | None] = {}
            for k, v in cl["set"].items():
                if not isinstance(k, str) or (v is not None and not isinstance(v, str)):
                    raise DeskNamingRulesError("rules_invalid", "拆句规则 clause.set 格式无效。")
                set_map[k] = v
            compiled_clauses.append(
                CompiledClause(
                    id=cl["id"],
                    regex=re.compile(_expand_tokens(cl["pattern"], tokens)),
                    set_map=set_map,
                    fallback=bool(cl.get("fallback", False)),
                )
            )
    except re.error as exc:
        raise DeskNamingRulesError("rules_invalid", f"拆句规则正则编译失败：{exc}") from exc

    compiled = CompiledRules(
        path=resolved,
        schema_version=version,
        fields=fields_map,
        file_name=dict(doc.get("fileName") or {}),
        dest=dict(doc.get("dest") or {}),
        dest_by_tier=dict(doc.get("destByTier") or {}),
        split_re=split_re,
        noise_re=noise_re,
        trim_value_re=trim_value_re,
        extracts=tuple(compiled_extracts),
        clauses=tuple(compiled_clauses),
    )
    _RULES_CACHE[resolved] = (stamp, compiled)
    return compiled


def get_rules() -> CompiledRules:
    return load_rules(DEFAULT_RULES_PATH)


def validate_field(
    key: str,
    value: Any,
    *,
    rules: CompiledRules | None = None,
) -> tuple[bool, Any]:
    """Validate place/event/picture/date/time/seq against the shared rules contract."""
    r = rules if rules is not None else get_rules()
    canonical_key = "picture" if key == "what" else key
    spec = r.fields.get(canonical_key)
    if spec is None:
        return False, f"不支持「{key}」这一格"

    if canonical_key in ("place", "event", "picture"):
        if not isinstance(value, str):
            return False, f"{spec.get('label', key)}必须是文字"
        if _phone_pack._has_lone_surrogate(value) or _phone_pack._CONTROL_OR_NEWLINE_RE.search(value):
            return False, f"{spec.get('label', key)}只能写一行，不能有换行或控制字符"
        cleaned = value.strip()
        max_len = int(spec.get("maxLength") or 30)
        if len(cleaned) > max_len:
            return False, f"{spec.get('label', key)}最多 {max_len} 个字"
        if any(ch in cleaned for ch in _FORBIDDEN_NAME_CHARS):
            return False, f"{spec.get('label', key)}不能包含 < > / \\"
        if (
            _phone_pack._EMBEDDED_PATH_RE.search(cleaned)
            or _phone_pack._ANY_PATH_RE.search(cleaned)
            or _phone_pack._PHOTOS_ASSET_ID_RE.search(cleaned)
            or _phone_pack._URL_RE.search(cleaned)
            or _phone_pack._EMAIL_RE.search(cleaned)
        ):
            return False, f"{spec.get('label', key)}不能包含路径、网址、邮箱或照片库标识"
        return True, cleaned

    if canonical_key == "date":
        if value is None:
            return True, None
        if not isinstance(value, str):
            return False, "拍摄日期格式不对"
        cleaned = value.strip()
        if not cleaned:
            return True, None
        m = _ISO_DATE_STRICT_RE.match(cleaned)
        if not m:
            return False, "拍摄日期请写成 YYYY-MM-DD"
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            date(y, mo, d)
        except ValueError:
            return False, "拍摄日期不存在"
        return True, f"{y:04d}-{mo:02d}-{d:02d}"

    if canonical_key == "time":
        if value is None:
            return True, None
        if not isinstance(value, str):
            return False, "拍摄时间格式不对"
        cleaned = value.strip()
        if not cleaned:
            return True, None
        m = _TIME_STRICT_RE.match(cleaned)
        if not m:
            return False, "拍摄时间请写成 HH:MM"
        hh, mm = int(m.group(1)), int(m.group(2))
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            return False, "拍摄时间不存在"
        return True, f"{hh:02d}:{mm:02d}"

    if canonical_key == "seq":
        if value is None:
            return True, None
        if isinstance(value, bool):
            return False, "序号格式不对"
        if isinstance(value, int):
            num = value
        elif isinstance(value, str):
            cleaned = value.strip()
            if not cleaned:
                return True, None
            num = parse_cn_int(cleaned)
            if num is None:
                return False, "序号请填 1 到 999 的数字"
        else:
            return False, "序号格式不对"
        min_v = int(spec.get("min", 1))
        max_v = int(spec.get("max", 999))
        if not (min_v <= num <= max_v):
            return False, f"序号要在 {min_v} 到 {max_v} 之间"
        return True, num

    return False, f"不支持「{key}」这一格"


def _resolve_today(today: date | str | None) -> date:
    if isinstance(today, date):
        return today
    if isinstance(today, str) and today.strip():
        m = _ISO_DATE_STRICT_RE.match(today.strip())
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return date.today()


def _base_year(base: Mapping[str, Any] | None) -> int | None:
    if not isinstance(base, Mapping):
        return None
    raw = base.get("date")
    if not isinstance(raw, str) or not raw.strip():
        return None
    digits = re.sub(r"[^0-9]", "", raw.strip())
    if len(digits) >= 4:
        return int(digits[:4])
    return None


def _apply_period(period: str | None, hour: int | None) -> int | None:
    if hour is None or hour < 0 or hour > 23:
        return None
    if not period:
        return hour
    if period in ("凌晨", "晚上", "夜里") and hour == 12:
        return 0
    if period == "夜里":
        if 1 <= hour <= 5:
            return hour
        return hour + 12 if hour < 12 else hour
    if period in ("下午", "傍晚", "晚上"):
        return hour + 12 if hour < 12 else hour
    if period == "中午":
        return hour + 12 if hour < 11 else hour
    return hour


def _extract_value(
    ex: CompiledExtract,
    m: re.Match[str],
    *,
    today_date: date,
    base_yr: int | None,
) -> tuple[bool, str | None, str]:
    """Return (valid, formatted_value, raw_text_for_unheard)."""
    if ex.id == "isoDate":
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            date(y, mo, d)
        except ValueError:
            return False, None, m.group(0).strip()
        return True, f"{y:04d}-{mo:02d}-{d:02d}", m.group(0).strip()

    if ex.id == "cnDate":
        raw_y = m.group(1)
        mo = parse_cn_int(m.group(2))
        d = parse_cn_int(m.group(3))
        if mo is None or d is None or not (1 <= mo <= 12 and 1 <= d <= 31):
            return False, None, m.group(0).strip()
        if raw_y:
            y = int(raw_y)
        elif base_yr is not None:
            y = base_yr
        else:
            y = today_date.year - 1 if (mo, d) > (today_date.month, today_date.day) else today_date.year
        try:
            date(y, mo, d)
        except ValueError:
            return False, None, m.group(0).strip()
        return True, f"{y:04d}-{mo:02d}-{d:02d}", m.group(0).strip()

    if ex.id == "clock":
        period = m.group(1)
        h = _apply_period(period, int(m.group(2)))
        minute = int(m.group(3))
        if h is None or not (0 <= h <= 23 and 0 <= minute <= 59):
            return False, None, m.group(0).strip()
        return True, f"{h:02d}:{minute:02d}", m.group(0).strip()

    if ex.id == "periodTime":
        period = m.group(1)
        raw_h = _parse_num_allow_zero(m.group(2))
        h = _apply_period(period, raw_h)
        if m.group(3):
            minute = 30
        elif m.group(4):
            minute = 15 if m.group(4) == "一刻" else 45
        elif m.group(5):
            minute = _parse_num_allow_zero(m.group(5))
        else:
            minute = 0
        if h is None or minute is None or not (0 <= h <= 23 and 0 <= minute <= 59):
            return False, None, m.group(0).strip()
        return True, f"{h:02d}:{minute:02d}", m.group(0).strip()

    if ex.id == "bareTime":
        lead = m.group(1) or ""
        raw_piece = m.group(0)[len(lead):].strip()
        h = _parse_num_allow_zero(m.group(2))
        if m.group(3):
            minute = 30
        elif m.group(4):
            minute = 15 if m.group(4) == "一刻" else 45
        elif m.group(5):
            minute = _parse_num_allow_zero(m.group(5))
        else:
            minute = 0
        if h is None or minute is None or not (0 <= h <= 23 and 0 <= minute <= 59):
            return False, None, raw_piece
        return True, f"{h:02d}:{minute:02d}", raw_piece

    return False, None, m.group(0).strip()


def is_explicit_non_fallback_clause(
    clause: str,
    *,
    rules: CompiledRules | None = None,
) -> bool:
    """Return True if clause matches an explicit clear* or seq* shared rule."""
    r = rules if rules is not None else get_rules()
    text = clause.strip()
    if not text:
        return False
    for cl in r.clauses:
        if cl.id.startswith(("clear", "seq")) and cl.regex.match(text):
            return True
    return False


def parse_sentence(
    text: str,
    *,
    today: date | str | None = None,
    base: Mapping[str, Any] | None = None,
    rules: CompiledRules | None = None,
) -> dict[str, Any]:
    """Parse one utterance strictly per desk_naming_rules.json semantics."""
    r = rules if rules is not None else get_rules()
    if not isinstance(text, str) or not text.strip():
        return {
            "set": {},
            "unheard": [],
            "fallback_clauses": [],
            "invalid_clauses": [],
            "extra_fallback_clauses": [],
            "matched_clauses": [],
        }

    today_date = _resolve_today(today)
    base_yr = _base_year(base)
    result_set: dict[str, Any] = {}
    unheard: list[str] = []
    fallback_clauses: list[dict[str, Any]] = []
    invalid_clauses: list[str] = []
    extra_fallback_clauses: list[str] = []
    matched_clauses: list[dict[str, Any]] = []

    work = text
    for ex in r.extracts:
        m = ex.regex.search(work)
        if not m:
            continue
        ok, val, raw_piece = _extract_value(ex, m, today_date=today_date, base_yr=base_yr)
        replacement = (m.group(1) or "") if ex.id == "bareTime" else ""
        work = work[:m.start()] + replacement + work[m.end():]
        if ok and val is not None:
            result_set[ex.to] = val
            matched_clauses.append({"id": ex.id, "clause": raw_piece, "set": {ex.to: val}, "fallback": False})
        else:
            if raw_piece:
                unheard.append(raw_piece)
                invalid_clauses.append(raw_piece)

    for raw_clause in r.split_re.split(work):
        clause = raw_clause.strip()
        if not clause or r.noise_re.fullmatch(clause):
            continue
        for cl in r.clauses:
            m = cl.regex.match(clause)
            if not m:
                continue
            if cl.fallback:
                if result_set.get("picture"):
                    unheard.append(clause)
                    extra_fallback_clauses.append(clause)
                    break
                pending_fb: dict[str, Any] = {}
                valid_fb = True
                for k, tmpl in cl.set_map.items():
                    if tmpl is None:
                        pending_fb[k] = None
                        continue
                    replaced = _PLACEHOLDER_RE.sub(lambda gm: m.group(int(gm.group(1))) or "", tmpl)
                    cleaned = r.trim_value_re.sub("", replaced.strip()).strip()
                    if not cleaned:
                        continue
                    ok, v = validate_field(k, cleaned, rules=r)
                    if not ok:
                        valid_fb = False
                        break
                    pending_fb[k] = v
                if not valid_fb:
                    unheard.append(clause)
                    invalid_clauses.append(clause)
                elif pending_fb:
                    result_set.update(pending_fb)
                    fallback_clauses.append({"id": cl.id, "clause": clause, "set": dict(pending_fb)})
                    matched_clauses.append({"id": cl.id, "clause": clause, "set": dict(pending_fb), "fallback": True})
                break

            pending: dict[str, Any] = {}
            valid = True
            for k, tmpl in cl.set_map.items():
                if tmpl is None:
                    pending[k] = None
                    continue
                replaced = _PLACEHOLDER_RE.sub(lambda gm: m.group(int(gm.group(1))) or "", tmpl)
                cleaned = r.trim_value_re.sub("", replaced.strip()).strip()
                if not cleaned:
                    continue
                ok, v = validate_field(k, cleaned, rules=r)
                if not ok:
                    valid = False
                    break
                pending[k] = v

            if not valid:
                unheard.append(clause)
                invalid_clauses.append(clause)
            elif pending:
                result_set.update(pending)
                if "picture" in pending:
                    # A later explicit picture clause supersedes any earlier fallback picture.
                    fallback_clauses.clear()
                matched_clauses.append({"id": cl.id, "clause": clause, "set": dict(pending), "fallback": False})
            break

    return {
        "set": result_set,
        "unheard": unheard,
        "fallback_clauses": fallback_clauses,
        "invalid_clauses": invalid_clauses,
        "extra_fallback_clauses": extra_fallback_clauses,
        "matched_clauses": matched_clauses,
    }


def resolve_dest(ai_dest: str, effective_tier: str, *, rules: CompiledRules | None = None) -> str:
    """Resolve effective destination from destByTier[ai_dest][effective_tier] with '*' fallback."""
    r = rules if rules is not None else get_rules()
    table = r.dest_by_tier.get(ai_dest)
    if not isinstance(table, Mapping):
        return "photo"
    return str(table.get(effective_tier, table.get("*", "photo")))


# Verify schemaVersion on startup; broken rules fail loudly instead of falling back.
get_rules()

__all__ = [
    "CompiledRules",
    "DEFAULT_RULES_PATH",
    "DeskNamingRulesError",
    "EXPECTED_SCHEMA_VERSION",
    "get_rules",
    "is_explicit_non_fallback_clause",
    "load_rules",
    "parse_cn_int",
    "parse_sentence",
    "resolve_dest",
    "validate_field",
]

#!/usr/bin/env python3
"""Bounded AI patch generation for selected, unlocked document blocks."""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from studio.project_store import DocumentBlock
    from typing import TypedDict

    class Proposal(TypedDict):
        replacements: dict[str, str]
        reply: str
        items: list[JsonRecord]



class AIPatchError(ValueError):
    pass


if __package__:
    from .constants import (
        SYSTEM_PROMPT,
    )
else:
    try:
        from studio.constants import (
            SYSTEM_PROMPT,
        )
    except ImportError:
        from constants import (
            SYSTEM_PROMPT,
        )


def build_patch_prompt(
    *,
    document_name: str,
    instruction: str,
    selected_blocks: list[DocumentBlock],
    surrounding_blocks: list[DocumentBlock],
    project_context: dict[str, str] | None = None,
    account_review_context: list[dict[str, str]] | None = None,
) -> str:
    if not selected_blocks:
        raise AIPatchError("未选择任何区块")
    selected_ids = [str(block.get("id") or "") for block in selected_blocks]
    if any(not value for value in selected_ids) or len(set(selected_ids)) != len(selected_ids):
        raise AIPatchError("选中区块 ID 无效")
    if any(block.get("locked") for block in selected_blocks):
        raise AIPatchError("选中区块包含已锁定内容")
    payload = {
        "document": document_name,
        "instruction": str(instruction or "").strip(),
        "selected_blocks": [
            {"id": block["id"], "title": block.get("title", ""), "body": block.get("body", "")}
            for block in selected_blocks
        ],
        "read_only_context": {
            "document_blocks": [
                {"id": block.get("id"), "title": block.get("title", ""), "body": block.get("body", "")}
                for block in surrounding_blocks
                if block.get("id") not in selected_ids
            ],
            "current_project": {
                "title": str((project_context or {}).get("title") or "")[:120],
                "platform": str((project_context or {}).get("platform") or "")[:80],
                "account": str((project_context or {}).get("account") or "")[:80],
                "persona": str((project_context or {}).get("persona") or "")[:240],
                "review_conclusion": str((project_context or {}).get("review_conclusion") or "")[:4_000],
                "next_constraint": str((project_context or {}).get("next_constraint") or "")[:2_000],
            },
            "same_account_review_conclusions": [
                {
                    "review_conclusion": str(item.get("review_conclusion") or "")[:4_000],
                    "next_constraint": str(item.get("next_constraint") or "")[:2_000],
                }
                for item in (account_review_context or [])
                if isinstance(item, dict)
            ][-12:],
        },
        "contract": {
            "only_ids": selected_ids,
            "all_selected_ids_required": True,
            "extra_ids_forbidden": True,
        },
    }
    if not payload["instruction"]:
        raise AIPatchError("修改要求不能为空")
    return json.dumps(payload, ensure_ascii=False, indent=2)


def parse_patch_response(text: str, *, selected_ids: list[str]) -> dict[str, str]:
    if text.strip().startswith("```"):
        raise AIPatchError("AI 返回不能使用代码围栏")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AIPatchError("AI 返回不是有效 JSON") from exc
    replacements = payload.get("replacements") if isinstance(payload, dict) else None
    if not isinstance(replacements, dict):
        raise AIPatchError("AI 返回缺少 replacements")
    if set(replacements) != set(selected_ids):
        raise AIPatchError("AI 返回区块与用户选择不一致")
    result: dict[str, str] = {}
    for block_id in selected_ids:
        value = replacements.get(block_id)
        if not isinstance(value, str):
            raise AIPatchError(f"区块 {block_id} 的正文必须是字符串")
        if len(value) > 50_000:
            raise AIPatchError(f"区块 {block_id} 超过长度限制")
        result[block_id] = value.strip()
    return result


def generate_patch(
    *,
    document_name: str,
    instruction: str,
    selected_blocks: list[DocumentBlock],
    surrounding_blocks: list[DocumentBlock],
    project_context: dict[str, str] | None = None,
    account_review_context: list[dict[str, str]] | None = None,
    generate_text: Callable[..., str],
    model: str | None = None,
    reasoning: str | None = None,
) -> dict[str, str]:
    prompt = build_patch_prompt(
        document_name=document_name,
        instruction=instruction,
        selected_blocks=selected_blocks,
        surrounding_blocks=surrounding_blocks,
        project_context=project_context,
        account_review_context=account_review_context,
    )
    text = generate_text(
        system_prompt=SYSTEM_PROMPT,
        user_prompt=prompt,
        model=model,
        reasoning_effort=reasoning,
    )
    return parse_patch_response(text, selected_ids=[block["id"] for block in selected_blocks])


_QUOTE_PATTERNS = (
    re.compile(r"「([^「」\n]{1,80})」"),
    re.compile(r"『([^『』\n]{1,80})』"),
    re.compile(r"“([^“”\n]{1,80})”"),
    re.compile(r'"([^"\n]{1,80})"'),
)
_BOOK_PATTERN = re.compile(r"《([^《》\n]{1,80})》")
_LATIN_NAME_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z][A-Za-z0-9_+-]{1,39}(?![A-Za-z0-9])")
_KNOWN_BRANDS = (
    "小红书", "抖音", "快手", "知乎", "微博", "微信", "公众号", "B站", "哔哩哔哩",
    "淘宝", "京东", "拼多多", "美团", "支付宝", "豆瓣", "百度", "腾讯", "阿里",
    "字节跳动", "华为", "苹果", "小米",
)
_CN_ORG_RE = re.compile(
    r"(?<![这那各个本该某好大小新老同上下很多少做发换选找去在到从把被给用看说讲写跟和与及的了是有没不都也就还才再])"
    r"([\u4e00-\u9fff]{2,6}(?:大学|学院|公司|集团|医院|银行|协会|杂志|工作室|市|省|县))"
)
_ACTION_VERBS = (
    "改了", "做了", "看了", "写了", "录了", "发了", "跑了", "花了", "等了", "熬了",
    "练了", "听了", "读了", "买了", "卖了", "赚了", "亏了", "跌了", "涨了", "试了",
    "剪了", "修了", "刷了", "走了", "开了", "去了", "来了", "用了", "找了", "学了",
    "教了", "问了", "重来", "重录", "重剪", "重写",
)
_POST_UNITS = r"(?:小时|分钟|公里|百分比|遍|次|天|周|月|年|秒|个|条|篇|张|页|元|块|毛|分|%|％|倍|成|折|人|位|家|套|件|本|部|句|字|段|镜|米|斤|克|度|岁|粉)"
_SCALE_UNITS = {"百": Decimal(100), "千": Decimal(1000), "万": Decimal(10000), "亿": Decimal(100000000)}
_ARABIC_NUM_RE = re.compile(
    rf"(?<!\d)(\d{{1,3}}(?:,\d{{3}})+|\d+(?:\.\d+)?)\s*([百千万亿]?)\s*({_POST_UNITS}?)"
)
_CN_DIGIT_MAP = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_SMALL_UNIT = {"十": 10, "百": 100, "千": 1000}
_CN_NUM_CHARS = "零〇一二两三四五六七八九十百千万亿"
_CN_DIGIT_CHARS = "零〇一二两三四五六七八九"
_CN_NUM_RE = re.compile(
    rf"(?P<verb>{'|'.join(_ACTION_VERBS)})?"
    rf"(?P<num>[{_CN_NUM_CHARS}]+(?:点[{_CN_DIGIT_CHARS}]+)?)"
    rf"(?P<scale>[百千万亿]?)"
    rf"(?P<unit>{_POST_UNITS}?)"
)
_DATE_CN_RE = re.compile(
    r"(?:(?P<y>\d{4}|[零〇一二三四五六七八九]{4})\s*年\s*)?"
    r"(?P<m>\d{1,2}|[一二三四五六七八九十]{1,3})\s*月\s*"
    r"(?P<d>\d{1,2}|[一二三四五六七八九十]{1,3})\s*(?:日|号)"
)
_DATE_ISO_RE = re.compile(r"(?<!\d)(?P<y>\d{4})[-/](?P<m>\d{1,2})[-/](?P<d>\d{1,2})(?!\d)")
_MERIDIEM_GROUP = r"(?:(?P<mer>凌晨|早上|早间|早晨|上午|中午|下午|傍晚|晚上|晚间|夜里|今晚|昨晚)\s*)?"
_TIME_COLON_RE = re.compile(rf"{_MERIDIEM_GROUP}(?<!\d)(?P<h>\d{{1,2}})\s*[:：]\s*(?P<m>\d{{2}})(?!\d)")
_TIME_DIAN_RE = re.compile(
    rf"{_MERIDIEM_GROUP}(?P<h>\d{{1,2}}|[零〇一二两三四五六七八九十]{{1,3}})\s*点"
    r"(?:\s*(?P<half>半)|\s*(?P<m>\d{2}|(?:\d{1,2}|[零〇一二三四五六七八九十]{1,3})\s*分)|\s*(?P<sharp>整|钟))?"
)
_PM_MERIDIEMS = frozenset({"下午", "傍晚", "晚上", "晚间", "夜里", "今晚", "昨晚"})
_AM_MERIDIEMS = frozenset({"凌晨", "早上", "早间", "早晨", "上午"})
_CN_IDIOM_AFTER = re.compile(r"^(?:别|不要|不能|记住|小心|注意|记得|一\b|分)")
_GENERIC_SINGLE_ONE_UNITS = frozenset({
    "个", "条", "点", "下", "些", "起", "样", "直", "般", "定", "会", "切", "边",
    "共", "眼", "生", "瞬", "步", "种", "类", "层", "面", "段", "句", "次", "遍",
})
_IGNORE_LATIN = frozenset({"AI", "OK", "TV", "APP", "URL", "ID", "PDF", "BGM", "PPT"})


def _canonical_decimal(val: Decimal) -> Decimal:
    """Normalize decimal so 800, 800.0, and 0.8*1000 compare and hash equal."""
    normalized = val.normalize()
    return Decimal(0) if normalized == 0 else normalized


def _parse_cn_number(raw: str) -> Decimal | None:
    s = str(raw or "").strip()
    if not s:
        return None
    # Decimal Chinese numeral (e.g. 零点八千, 一点二万, 一点五).
    if "点" in s:
        scale = Decimal(1)
        if s[-1] in _SCALE_UNITS:
            scale = _SCALE_UNITS[s[-1]]
            s = s[:-1]
        parts = s.split("点", 1)
        if len(parts) != 2 or not parts[1]:
            return None
        int_part = _parse_cn_number(parts[0]) if parts[0] else Decimal(0)
        if int_part is None:
            return None
        frac_digits: list[str] = []
        for ch in parts[1]:
            d = _CN_DIGIT_MAP.get(ch)
            if d is None:
                return None
            frac_digits.append(str(d))
        try:
            frac_val = Decimal(f"0.{''.join(frac_digits)}")
        except InvalidOperation:
            return None
        return _canonical_decimal((int_part + frac_val) * scale)

    # Pure digit string with no magnitude units (e.g. 二零二六, 八).
    if all(ch in _CN_DIGIT_MAP for ch in s):
        digits = "".join(str(_CN_DIGIT_MAP[ch]) for ch in s)
        return _canonical_decimal(Decimal(digits))

    total = 0
    section = 0
    current = 0
    has_current = False
    last_unit = 0
    saw_zero = False
    for ch in s:
        if ch in _CN_DIGIT_MAP:
            d = _CN_DIGIT_MAP[ch]
            if d == 0:
                saw_zero = True
                current = 0
                has_current = False
            else:
                current = d
                has_current = True
        elif ch in _CN_SMALL_UNIT:
            unit = _CN_SMALL_UNIT[ch]
            num = current if has_current else 1
            section += num * unit
            current = 0
            has_current = False
            last_unit = unit
            saw_zero = False
        elif ch == "万":
            if has_current:
                section += current
                current = 0
                has_current = False
            total += (section if section else 1) * 10_000
            section = 0
            last_unit = 10_000
            saw_zero = False
        elif ch == "亿":
            if has_current:
                section += current
                current = 0
                has_current = False
            total = (total + (section if section else 1)) * 100_000_000
            section = 0
            last_unit = 100_000_000
            saw_zero = False
        else:
            return None

    if has_current:
        # Colloquial shorthand: 一万二 -> 12000, 两千五 -> 2500, 二亿五 -> 250000000.
        if not saw_zero and last_unit >= 100:
            section += current * (last_unit // 10)
        else:
            section += current
    return _canonical_decimal(Decimal(total + section))


def _parse_int_token(raw: str | None) -> int | None:
    if raw is None:
        return None
    s = raw.strip().rstrip("分").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    val = _parse_cn_number(s)
    if val is None or val != val.to_integral_value():
        return None
    return int(val)


def _normalize_hour(hour: int, mer: str | None) -> tuple[int, bool]:
    if not mer:
        return hour, True
    if mer == "凌晨" and hour == 12:
        return 0, False
    if mer == "中午" and hour in (1, 2):
        return hour + 12, False
    if mer in _PM_MERIDIEMS and 1 <= hour <= 11:
        return hour + 12, False
    return hour, False


def _overlaps(span: tuple[int, int], used_spans: Sequence[tuple[int, int]]) -> bool:
    s, e = span
    return any(s < ue and e > us for us, ue in used_spans)


def _extract_dates(text: str) -> list[tuple[tuple[int | None, int, int], str, tuple[int, int]]]:
    out: list[tuple[tuple[int | None, int, int], str, tuple[int, int]]] = []
    spans: list[tuple[int, int]] = []
    for pat in (_DATE_ISO_RE, _DATE_CN_RE):
        for match in pat.finditer(text):
            span = match.span()
            if _overlaps(span, spans):
                continue
            y = _parse_int_token(match.group("y"))
            m = _parse_int_token(match.group("m"))
            d = _parse_int_token(match.group("d"))
            if m is None or d is None or not (1 <= m <= 12) or not (1 <= d <= 31):
                continue
            out.append(((y, m, d), match.group(0), span))
            spans.append(span)
    return out


def _extract_times(
    text: str,
    consumed_spans: Sequence[tuple[int, int]],
) -> list[tuple[tuple[int, int, bool], str, tuple[int, int]]]:
    out: list[tuple[tuple[int, int, bool], str, tuple[int, int]]] = []
    spans = list(consumed_spans)
    for match in _TIME_COLON_RE.finditer(text):
        span = match.span()
        if _overlaps(span, spans):
            continue
        raw_h = _parse_int_token(match.group("h"))
        raw_m = _parse_int_token(match.group("m"))
        if raw_h is None or raw_m is None or not (0 <= raw_h <= 23) or not (0 <= raw_m <= 59):
            continue
        h, amb = _normalize_hour(raw_h, match.group("mer"))
        out.append(((h, raw_m, amb), match.group(0), span))
        spans.append(span)

    for match in _TIME_DIAN_RE.finditer(text):
        span = match.span()
        if _overlaps(span, spans):
            continue
        h_raw = match.group("h")
        mer = match.group("mer")
        has_half = bool(match.group("half"))
        m_raw = match.group("m")
        has_sharp = bool(match.group("sharp"))
        # Guard against colloquial 一点 ("a little") and 两点 ("two points").
        if h_raw in ("一", "二", "两") and not mer and not has_half and not m_raw and not has_sharp:
            continue
        raw_h = _parse_int_token(h_raw)
        if raw_h is None or not (0 <= raw_h <= 23):
            continue
        if has_half:
            raw_m = 30
        elif m_raw:
            raw_m = _parse_int_token(m_raw)
            if raw_m is None or not (0 <= raw_m <= 59):
                continue
        else:
            raw_m = 0
        h, amb = _normalize_hour(raw_h, mer)
        out.append(((h, raw_m, amb), match.group(0), span))
        spans.append(span)
    return out


def _extract_numbers(
    text: str,
    consumed_spans: Sequence[tuple[int, int]],
) -> list[tuple[Decimal, str, tuple[int, int]]]:
    out: list[tuple[Decimal, str, tuple[int, int]]] = []
    spans = list(consumed_spans)

    for match in _ARABIC_NUM_RE.finditer(text):
        span = match.span()
        if _overlaps(span, spans):
            continue
        num_str = match.group(1).replace(",", "")
        scale = _SCALE_UNITS.get(match.group(2), Decimal(1))
        try:
            val = _canonical_decimal(Decimal(num_str) * scale)
        except InvalidOperation:
            continue
        out.append((val, match.group(0).strip(), span))
        spans.append(span)

    for match in _CN_NUM_RE.finditer(text):
        span = match.span()
        if _overlaps(span, spans):
            continue
        verb = match.group("verb") or ""
        num = match.group("num")
        scale = match.group("scale") or ""
        unit = match.group("unit") or ""
        has_mag = any(ch in _SCALE_UNITS for ch in (num + scale))
        if not has_mag and not unit and not verb:
            continue
        if num in ("千万", "万一") and not verb:
            continue
        if num in ("一", "两") and unit in _GENERIC_SINGLE_ONE_UNITS and not verb:
            continue
        if num == "一" and unit in ("天", "周", "月", "年") and not verb:
            continue
        if num == "十" and unit == "分" and not verb:
            continue
        if num == "千万" or (num == "一" and unit == "万" and _CN_IDIOM_AFTER.search(text[span[1]:])):
            continue
        if has_mag and not unit and not verb and _CN_IDIOM_AFTER.search(text[span[1]:]):
            continue
        val = _parse_cn_number(num + scale)
        if val is None:
            continue
        # Skip single-character colloquial "一个/一种" already filtered; skip spurious "十分"
        out.append((val, match.group(0).strip(), span))
        spans.append(span)

    return out


def _normalize_corpus(sources: Sequence[str]) -> tuple[str, str]:
    joined = "\n".join(str(item or "") for item in sources if item)
    compact = re.sub(r"\s+", "", joined)
    return compact, joined.lower()


def _date_in_corpus(date_key: tuple[int | None, int, int], corpus_dates: set[tuple[int | None, int, int]]) -> bool:
    cy, cm, cd = date_key
    if cy is not None:
        return (cy, cm, cd) in corpus_dates
    return any(sm == cm and sd == cd for _, sm, sd in corpus_dates)


def _time_in_corpus(time_key: tuple[int, int, bool], corpus_times: set[tuple[int, int]]) -> bool:
    ch, cm, amb = time_key
    if (ch, cm) in corpus_times:
        return True
    if amb and 1 <= ch <= 11 and (ch + 12, cm) in corpus_times:
        return True
    return False


def _add_unique(out: list[str], seen: set[str], value: str) -> None:
    cleaned = value.strip()
    if cleaned and cleaned not in seen:
        seen.add(cleaned)
        out.append(cleaned)


def find_invented(candidate_text: str, sources: Sequence[str]) -> list[str]:
    """Flag numbers, dates, times, quoted phrases, book titles, and proper nouns absent from `sources`."""
    text = str(candidate_text or "")
    if not text.strip():
        return []
    joined_sources = "\n".join(str(item or "") for item in sources if item)
    compact, lower_joined = _normalize_corpus(sources)
    found: list[str] = []
    seen: set[str] = set()

    # Build corpus value sets for dates, times, and numbers (compared by value, not spelling).
    src_dates_raw = _extract_dates(joined_sources)
    src_consumed = [sp for _, _, sp in src_dates_raw]
    src_times_raw = _extract_times(joined_sources, src_consumed)
    src_consumed.extend(sp for _, _, sp in src_times_raw)
    src_nums_raw = _extract_numbers(joined_sources, src_consumed)

    corpus_dates = {dk for dk, _, _ in src_dates_raw}
    corpus_times = {(h, m) for (h, m, _), _, _ in src_times_raw}
    corpus_nums = {val for val, _, _ in src_nums_raw}

    # 1. Quoted text.
    for pat in _QUOTE_PATTERNS:
        for match in pat.finditer(text):
            inner = match.group(1).strip()
            inner_compact = re.sub(r"\s+", "", inner)
            if inner_compact and inner_compact not in compact:
                _add_unique(found, seen, inner)

    # 2. Book / work titles.
    for match in _BOOK_PATTERN.finditer(text):
        inner = match.group(1).strip()
        inner_compact = re.sub(r"\s+", "", inner)
        if inner_compact and inner_compact not in compact:
            _add_unique(found, seen, inner)

    # 3. Dates (by calendar value).
    cand_dates = _extract_dates(text)
    consumed = [sp for _, _, sp in cand_dates]
    for date_key, phrase, _ in cand_dates:
        if not _date_in_corpus(date_key, corpus_dates):
            _add_unique(found, seen, phrase)

    # 4. Times (by clock value).
    cand_times = _extract_times(text, consumed)
    consumed.extend(sp for _, _, sp in cand_times)
    for time_key, phrase, _ in cand_times:
        if not _time_in_corpus(time_key, corpus_times):
            _add_unique(found, seen, phrase)

    # 5. Numbers (by numeric value, handling 万/千/百/亿 & Chinese numerals).
    cand_nums = _extract_numbers(text, consumed)
    for val, phrase, _ in cand_nums:
        if val not in corpus_nums:
            _add_unique(found, seen, phrase)

    # 6. Latin proper nouns / brands and known Chinese brands/orgs.
    for match in _LATIN_NAME_RE.finditer(text):
        token = match.group(0)
        if token in _IGNORE_LATIN:
            continue
        if token.lower() not in lower_joined:
            _add_unique(found, seen, token)

    for brand in _KNOWN_BRANDS:
        if brand in text and brand not in compact:
            _add_unique(found, seen, brand)

    for match in _CN_ORG_RE.finditer(text):
        name = match.group(1)
        if name not in compact:
            _add_unique(found, seen, name)

    return found


def parse_proposal_response(
    text: str,
    *,
    selected_ids: list[str],
    source_texts: Sequence[str] = (),
) -> Proposal:
    """Parse a proposal response strictly; ignore any model-claimed `invented` field."""
    if text.strip().startswith("```"):
        raise AIPatchError("AI 返回不能使用代码围栏")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AIPatchError("AI 返回不是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise AIPatchError("AI 返回必须是对象")
    replacements = payload.get("replacements")
    if not isinstance(replacements, dict):
        raise AIPatchError("AI 返回缺少 replacements")
    if set(replacements) != set(selected_ids):
        raise AIPatchError("AI 返回区块与用户选择不一致")
    reply = payload.get("reply")
    if not isinstance(reply, str) or not reply.strip():
        raise AIPatchError("AI 返回缺少 reply")

    parsed_replacements: dict[str, str] = {}
    items: list[dict[str, Any]] = []
    for block_id in selected_ids:
        value = replacements.get(block_id)
        if not isinstance(value, str):
            raise AIPatchError(f"区块 {block_id} 的正文必须是字符串")
        if len(value) > 50_000:
            raise AIPatchError(f"区块 {block_id} 超过长度限制")
        cleaned = value.strip()
        parsed_replacements[block_id] = cleaned
        items.append({
            "id": block_id,
            "text": cleaned,
            "invented": find_invented(cleaned, source_texts),
        })
    return {
        "replacements": parsed_replacements,
        "reply": reply.strip(),
        "items": items,
    }


def generate_proposal(
    *,
    document_name: str,
    instruction: str,
    selected_blocks: list[DocumentBlock],
    surrounding_blocks: list[DocumentBlock],
    project_context: dict[str, str] | None = None,
    account_review_context: list[dict[str, str]] | None = None,
    reference_texts: Sequence[str] = (),
    generate_text: Callable[..., str],
    model: str | None = None,
    reasoning: str | None = None,
) -> Proposal:
    """Generate a bounded proposal with `reply` and locally-computed `invented` markers.

    Reuses `build_patch_prompt` without modifying `generate_patch`. Never asks the
    model for `invented` and never trusts any `invented` field the model returns.
    """
    base_prompt = build_patch_prompt(
        document_name=document_name,
        instruction=instruction,
        selected_blocks=selected_blocks,
        surrounding_blocks=surrounding_blocks,
        project_context=project_context,
        account_review_context=account_review_context,
    )
    payload = json.loads(base_prompt)
    selected_ids = [block["id"] for block in selected_blocks]
    payload["contract"]["reply_required"] = True
    payload["contract"]["output_format"] = {
        "replacements": {bid: "<改好的正文>" for bid in selected_ids},
        "reply": "<一句话说明改了什么>",
    }
    prompt = json.dumps(payload, ensure_ascii=False, indent=2)

    text = generate_text(
        system_prompt=SYSTEM_PROMPT,
        user_prompt=prompt,
        model=model,
        reasoning_effort=reasoning,
    )

    sources: list[str] = [str(instruction or "")]
    for blk in selected_blocks:
        sources.append(str(blk.get("title") or ""))
        sources.append(str(blk.get("body") or ""))
    for blk in surrounding_blocks:
        sources.append(str(blk.get("title") or ""))
        sources.append(str(blk.get("body") or ""))
    if project_context:
        for val in project_context.values():
            if val:
                sources.append(str(val))
    sources.extend(str(ref) for ref in reference_texts if ref)

    return parse_proposal_response(text, selected_ids=selected_ids, source_texts=sources)

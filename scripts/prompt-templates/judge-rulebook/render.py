"""由 rules.json 生成「判片规矩」手机页与给 AI 的照片/视频说明书。

网页用法：render.py <输出 index.html> <令牌来源页面> [--notes <路径>]
代码调用：load_rulebook() / rulebook_version() / valid_rule_ids() / build_prompt("photo"|"video")
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from typing import TypedDict

    class Rulebook(TypedDict, total=False):
        version: str
        tiers: list[dict[str, str]]
        groups: list[JsonRecord]


RULES_PATH = Path(__file__).with_name("rules.json")
BY = {"user": "你定的", "doc": "你以前写的", "ai": "AI 补的"}

FOUR_TIERS = ("完美", "不错", "冷处理", "删除")
PERFECT_HITS = ("场景佳", "故事感佳", "难以复刻", "表情自然", "光影好看", "模特好看")
R4_PHOTO_FLAWS = ("误拍", "糊", "闭眼", "没拍到人", "挡住", "表情差", "构图差", "跑焦", "什么都体现不了", "无")
R4_VIDEO_FLAWS = ("误拍", "糊", "闭眼", "没拍到人", "挡住", "朝地", "表情差", "构图差", "跑焦", "什么都体现不了", "无")

PROMPT_GROUPS_BY_KIND: Mapping[str, tuple[str, ...]] = {
    "photo": ("common", "best", "good", "cold", "cut", "info", "live"),
    "video": ("common", "best", "good", "cold", "cut", "info", "video"),
}

_CSS = """
:root{--bg:#fff;--ink:#17211f;--soft:#5b6967;--line:#dfe5e4;--sunk:#f3f6f6;--acc:#177078;--acc-s:#e3f2f3;--warn:#8a4b00;--warn-s:#fdf1e0;--cut:#a3352b;--cut-s:#fbe9e7}
@media (prefers-color-scheme:dark){:root{--bg:#0f1516;--ink:#e6eceb;--soft:#9fadab;--line:#2b3637;--sunk:#182021;--acc:#74c7cf;--acc-s:#173336;--warn:#f0b56a;--warn-s:#33260f;--cut:#f19a90;--cut-s:#3a1d1a;color-scheme:dark}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--app-font-family)}
main{max-width:640px;margin:0 auto;padding:28px max(20px,env(safe-area-inset-right)) 56px max(20px,env(safe-area-inset-left))}
h1,h2,p,dl,dd,ol{margin:0}.soft{color:var(--soft)}header p{margin-top:8px}
section{margin-top:36px}h2{display:flex;justify-content:space-between;align-items:baseline}h2 small{color:var(--soft)}
.ask{margin-top:14px;background:var(--warn-s);border-radius:14px;padding:4px 16px}.ask>div{padding:14px 0;display:grid;gap:5px}.ask>div+div{border-top:1px solid color-mix(in srgb,var(--warn) 25%,transparent)}
.ask a{color:var(--warn);text-decoration:none;font-weight:600}
.flow{list-style:none;padding:0;margin-top:14px;counter-reset:f}.flow li{counter-increment:f;display:grid;grid-template-columns:28px 1fr;column-gap:12px;padding-bottom:16px;position:relative}
.flow li::before{content:counter(f);width:28px;height:28px;border-radius:50%;background:var(--acc);color:var(--bg);display:grid;place-items:center;font-size:var(--ty-body-size);font-weight:600;z-index:1}
.flow li:not(:last-child)::after{content:"";position:absolute;left:13px;top:28px;bottom:0;width:2px;background:var(--line)}.flow .m{display:grid;gap:2px;padding-top:3px}
.rule{border-bottom:1px solid var(--line)}.rule summary{list-style:none;cursor:pointer;display:grid;grid-template-columns:32px 1fr 14px;gap:8px;padding:16px 0;align-items:start}
.rule-head{display:grid;grid-template-columns:32px 1fr;gap:8px;padding:16px 0;align-items:start}
.rule summary::-webkit-details-marker{display:none}.rule summary::after{content:"";width:8px;height:8px;margin-top:5px;border-right:2px solid var(--soft);border-bottom:2px solid var(--soft);transform:rotate(45deg)}.rule[open] summary::after{transform:translateY(4px) rotate(225deg)}
.no{color:var(--soft);padding-top:3px}.rule .m{display:grid;gap:4px;min-width:0}.tags{display:flex;flex-wrap:wrap;gap:6px;margin-top:4px}.tags>span{padding:3px 8px;border-radius:6px}
.tier{border:1.5px solid currentColor;transform:rotate(-3deg);padding:2px 7px!important}.tier.best{color:var(--bg);background:var(--acc);border-color:var(--acc)}.tier.good{color:var(--acc)}.tier.cold{color:var(--soft)}.tier.cut{color:var(--cut)}
.by.user{background:var(--acc-s);color:var(--acc)}.by.doc{background:var(--warn-s);color:var(--warn)}.by.ai{background:var(--sunk);color:var(--soft)}
.four{margin-top:20px;border:1px solid var(--line);border-radius:14px;padding:0 16px}.four>div{display:grid;grid-template-columns:76px 1fr;gap:12px;padding:14px 0;align-items:start}.four>div+div{border-top:1px solid var(--line)}.four .tier{justify-self:start;border-radius:6px}.four .m{display:grid;gap:3px}
.rule dl{background:var(--sunk);border-radius:12px;padding:14px 16px;margin:0 0 16px 40px}.rule dt{color:var(--soft);font-size:var(--ty-body-size)}.rule dd+dt{margin-top:12px}.rule dd{margin-top:2px;overflow-wrap:anywhere}
.list>div{padding:14px 0;border-bottom:1px solid var(--line);display:grid;gap:3px}.row{display:flex;justify-content:space-between;gap:12px;align-items:baseline}.row .soft{flex:none}
.reply{margin-top:14px;background:var(--acc-s);border-radius:14px;padding:16px;display:grid;gap:8px}.reply b{color:var(--acc)}
:focus-visible{outline:2px solid var(--acc);outline-offset:3px}
"""


def load_rulebook(rules_path: Path | None = None, *, version: str | None = None) -> Rulebook:
    path = Path(rules_path) if rules_path is not None else RULES_PATH
    if version is not None:
        current = load_rulebook(path)
        if version == rulebook_version(current):
            return current
        if not version.startswith("r") or not version[1:].isdigit() or int(version[1:]) >= current["edition"]:
            raise ValueError("invalid rulebook version")
        frozen = load_rulebook(path.with_name(f"rules-{version}.json"))
        if rulebook_version(frozen) != version:
            raise ValueError("frozen rulebook edition mismatch")
        return frozen
    if path.is_symlink():
        raise FileNotFoundError(path)
    book = json.loads(path.read_bytes().decode("utf-8"))
    if not isinstance(book, dict):
        raise ValueError("rulebook must be a JSON object")
    edition = book.get("edition")
    if isinstance(edition, bool) or not isinstance(edition, int) or edition < 1:
        raise ValueError("invalid rulebook edition")
    tiers = book.get("tiers")
    groups = book.get("groups")
    asks = book.get("asks", [])
    if not isinstance(tiers, list) or not tiers or not isinstance(groups, list) or not groups or not isinstance(asks, list):
        raise ValueError("incomplete rulebook structure")
    rules = [r for g in groups for r in g["rules"]]
    if len({r["id"] for r in rules}) != len(rules) or {a["rule"] for a in asks} - {r["id"] for r in rules}:
        raise ValueError("编号重复，或「等你定」指向不存在的规矩")
    return book


def load_batch_rulebook(version: str | None) -> Rulebook:
    """Allow pre-archive batches to display the current catalog without rendering an old prompt."""
    if version and version.startswith("r") and version[1:].isdigit():
        archive = RULES_PATH.with_name(f"rules-{version}.json")
        try:
            archive.lstat()
        except FileNotFoundError:
            current = load_rulebook()
            if int(version[1:]) < current["edition"]:
                return current
    return load_rulebook(version=version if version and version.startswith("r") else None)


def rulebook_version(book: Rulebook | None = None, *, rules_path: Path | None = None, version: str | None = None) -> str:
    loaded = book if book is not None else load_rulebook(rules_path, version=version)
    return f"r{loaded['edition']}"


def _is_for_ai(rule: JsonRecord) -> bool:
    return rule.get("forAI", True) is not False


def valid_rule_ids(
    kind: str | None = None,
    *,
    for_ai_only: bool = True,
    book: Rulebook | None = None,
    rules_path: Path | None = None,
    version: str | None = None,
) -> frozenset[str]:
    loaded = book if book is not None else load_rulebook(rules_path, version=version)
    allowed_groups: set[str] | None = None
    if kind is not None:
        if kind not in PROMPT_GROUPS_BY_KIND:
            raise ValueError(f"unsupported rulebook kind: {kind}")
        allowed_groups = set(PROMPT_GROUPS_BY_KIND[kind])
    ids: list[str] = []
    for g in loaded["groups"]:
        if allowed_groups is not None and g["id"] not in allowed_groups:
            continue
        for r in g["rules"]:
            if for_ai_only and not _is_for_ai(r):
                continue
            ids.append(str(r["id"]))
    return frozenset(ids)


def _format_tiers_section(book: Rulebook) -> list[str]:
    lines = ["四档定义与去处："]
    for t in book["tiers"]:
        lines.append(f"- `{t['name']}`：{t['how']}。去处：{t['to']}。")
    return lines


def _format_rules_section(book: Rulebook, kind: str) -> list[str]:
    allowed = set(PROMPT_GROUPS_BY_KIND[kind])
    lines = ["适用规矩（每条带编号，判断时必须遵守并在 `rule` 里写出主要规矩编号）："]
    for g in book["groups"]:
        if g["id"] not in allowed:
            continue
        ai_rules = [r for r in g["rules"] if _is_for_ai(r)]
        if not ai_rules:
            continue
        lines.append(f"### {g['name']}")
        for r in ai_rules:
            lines.append(f"- [{r['id']}] {r['title']}：{r['body']}")
    return lines


def build_prompt(kind: str, *, rules_path: Path | None = None, version: str | None = None) -> str:
    if kind not in PROMPT_GROUPS_BY_KIND:
        raise ValueError(f"unsupported prompt kind: {kind}")
    book = load_rulebook(rules_path, version=version)
    version = rulebook_version(book)
    tiers_text = "\n".join(_format_tiers_section(book))
    rules_text = "\n".join(_format_rules_section(book, kind))
    cold_example = "冷4" if book["edition"] >= 6 else "冷3"
    if book["edition"] >= 6:
        rules_text += (
            "\n命中信1、信2 时，info 的 text、numbers、address 要抄全，密码、验证码、完整卡号和证件号仍不抄。"
            "命中信1、删6 时，flaw 可以写无。"
        )
        if kind == "photo":
            rules_text += "命中冷4 时，uncertain 写 true。"

    hits_text = "、".join(PERFECT_HITS)

    if book["edition"] >= 6:
        place_hint = (
            "地点写人在哪（城市、校区、车站、场馆、街区），写到能确认的最细一级。"
            "包装、餐盒、餐盘、杯子、衣服、票据、屏幕上的店名和品牌名不算地点。"
            "画面里的文字只有拍到门头、站牌、路牌、建筑名时才可作地点依据。拿不准写空，不猜。"
            "截图按来源写手机截图或电脑截图"
        )
        place_why_hint = "写出画面中可核实的门头、站牌、路牌、建筑名，没有写空"
    else:
        # Frozen batches must reproduce the original photo and video prompts byte for byte.
        place_hint = "地点写到能确认的最细一级，拿不准写到城市；截图写手机截图或电脑截图；认不出写空"
        place_why_hint = "凭什么这么说：招牌、路牌、地标、车牌归属地、校服；没有写空"
    event_hint = "正式活动用全名，带可确认的年份或届次；其他写做了什么，如修电动车坐垫；不用日常、资料留存、随拍、记录、打卡、留档；认不出写空"
    picture_hint = "画面短语，写谁或什么在做什么，2到8字，不重复地点和事件；同一画面用同一个词；比赛写号码布加动作，最多12字，号码只抄看得清的，如A23冲线"

    if kind == "photo":
        flaws_text = "、".join(R4_PHOTO_FLAWS)
        return (
            f"给一位旅行、体育、校园生活短视频创作者的照片粗分四档，并给每张写一句画面短语（规范版本：{version}）。"
            "图在 `图/`，编号、第几趟、类型和地点名（`place`，没有地点名时为空）见 `清单.csv`。\n\n"
            "做法：\n"
            "1. 每一张都要真的打开看图，眼睛和对焦看不清就放大看，不许按编号或前后顺序猜。看不到图就停下说明，不要编。\n"
            "2. 全部看完再定档，标准前后一致。同一批里动作一样的几张，留最好的一张（先挑主要的人都睁眼的），"
            "其余重复过多明显用不到的判 `删除`（`rule` 写 `删3`）；整组都不合格整组判 `删除`（`rule` 写 `删4`）；"
            "动作或瞬间不同的各自按自己的好坏评，不因为像就降档。\n"
            "3. 只读这个文件夹，不联网，不把图复制到别处，不改图。唯一要写的文件是 `结果.json`。\n\n"
            f"{tiers_text}\n\n"
            f"{rules_text}\n\n"
            "`结果.json` 是一个数组，每张一项，不多不少，字段一个不能少：\n"
            '{"n":"编号","seen":"画面里是什么，12 字内","tier":"完美、不错、冷处理、删除 四选一",'
            '"score":0到100的整数,"reason":"为什么，20 字内，用大白话","uncertain":true或false,'
            f'"flaw":"{flaws_text} 选一","rule":"上面规矩里存在的主要编号，如 完1、好4、{cold_example}、删1",'
            '"fix":"待修要做什么，没有写无",'
            f'"hit":"完美时必选 {hits_text} 之一，不是完美写无",'
            f'"picture":"{picture_hint}","info":{{\n'
            ' "scene":"具体是什么场合，如 校园田径赛、机场候机、火锅店吃饭",\n'
            f' "place":"{place_hint}",\n'
            f' "place_why":"{place_why_hint}",\n'
            ' "text":["画面里所有看得清的字，原样抄：招牌、横幅、号码布、屏幕标题、票据、包装"],\n'
            ' "numbers":["号码布号、车牌、门牌、航班、房号、电话、价格、比分、成绩，注明是什么，如 号码布 A1023"],\n'
            ' "address":"看得到的完整地址，没有写空",\n'
            ' "people":[{"where":"在画面哪里","look":"看得见的样子：大概年龄段、发型、眼镜、胡子、体型、衣服颜色款式、配饰","doing":"在做什么","face":"表情","name":"只有画面里的字写明了名字（名牌、号码布、字幕）才写，否则写空","is_main":true或false}],\n'
            ' "count":"总人数，数不清写大约",\n'
            ' "objects":["重要物件、品牌、型号、食物、交通工具、奖牌证书"],\n'
            ' "time_hint":"早上、中午、傍晚、夜里，和看得出的节日、天气",\n'
            f' "event":"{event_hint}",\n'
            ' "use":"适合当什么：封面、配图、空镜、过场、纪念、资料",\n'
            ' "note":"别的值得记的"}}\n\n'
            "输出约束：\n"
            f"- `tier` 只能是 `完美`、`不错`、`冷处理`、`删除` 之一；不按比例限制「完美」张数。\n"
            f"- `tier` 为 `完美` 时，`hit` 必须填写六条之一（{hits_text}）；不是 `完美` 时 `hit` 写 `无`。\n"
            "- `rule` 必须是上面适用规矩中存在的编号。\n"
            "- 只有 `tier` 为 `删除` 时才允许 `flaw` 不是 `无`；能通过调亮、P 图、AIGC 救回来的写 `fix` 且不要判 `删除`（`删除` 时 `fix` 必须写 `无`）。\n"
            "- 画面短语只写看得见的，不写日期、地点猜测、好坏评价，不用「高光、精选、最好看」。画面里有相机、脚架、收音这类创作工具时要写出来。\n"
            "- 理由要让没见过编号的人也看懂：不许提编号，也不写「上一张」「另一张」。\n"
            "- `info` 里能写的都写全，宁多勿漏；没有的列表写 []，没有的文字写空字符串。看脸猜是谁不算数，只按画面里的字写名字。外貌只写看得见的，不评价美丑。\n"
            "- 屏幕、证件、银行卡上的密码、验证码、完整身份证号和卡号不抄，写「有证件」这类就行。\n"
            "- 写完核对条数和清单一致，最后只回复四档各几张。\n"
        )

    flaws_text = "|".join(R4_VIDEO_FLAWS)
    return (
        f"给一位旅行、体育、校园生活短视频创作者的视频素材按时间切段，并给每一段粗分四档（规范版本：{version}）。"
        "图在 `图/`，每张图的编号、用途和时间范围见 `清单.csv`。\n\n"
        "输入说明：\n"
        "- `图/` 里每张是 4×4 共 16 格拼图，每格左上角标了画面对应的秒数；本次不提供声音，不审音频，只按画面判断。\n"
        "- `清单.csv` 里标 `视频拼图` 的是视频按时间顺序排列的拼图，标 `核对图` 的是混入的单张核对拼图。\n\n"
        "做法：\n"
        "1. 每一张图都要真的打开看，不许按编号或前后顺序猜；看不到图就停下说明，不要编。\n"
        "2. 只读当前目录，不联网，不把图复制到别处，不改图。唯一要写的文件是 `结果.json`。\n"
        "3. 先为 `清单.csv` 里的每一张图（包括 `核对图`）填写 `sheets`，写出这张图里看到了什么（`seen`，12 字内）。\n"
        "4. 再只根据标了 `视频拼图` 的拼图，按时间顺序把本轮覆盖的总时间范围切分成 `segments`；不要把 `核对图` 的内容写进 `segments`。\n"
        "5. 切段规则：换了事、换了地方、换了话题或画面主体明显变化就切；每段首尾相接、不重不漏、严格落在给定起止毫秒内，且单段不超过 120000 毫秒（120 秒）。\n\n"
        f"{tiers_text}\n\n"
        f"{rules_text}\n\n"
        "`结果.json` 是一个 JSON 对象，包含 `sheets` 和 `segments` 两个字段：\n"
        "{\n"
        '  "sheets": [\n'
        '    {"n": "编号", "seen": "画面里是什么，12字内"}\n'
        "  ],\n"
        '  "segments": [\n'
        "    {\n"
        '      "startMs": 0,\n'
        '      "endMs": 32000,\n'
        f'      "line": "{picture_hint}",\n'
        '      "tier": "完美|不错|冷处理|删除",\n'
        '      "reason": "为什么给这一档，用大白话",\n'
        f'      "flaw": "{flaws_text}",\n'
        f'      "rule": "上面规矩里存在的主要编号，如 片3、好4、{cold_example}、删1",\n'
        '      "fix": "待修要做什么，没有写无",\n'
        f'      "hit": "完美时必选 {hits_text} 之一，不是完美写无",\n'
        '      "bestMs": 14000,\n'
        '      "info": {\n'
        '        "scene": "具体是什么场合，如 校园田径赛、机场候机、火锅店吃饭",\n'
        f'        "place": "{place_hint}",\n'
        f'        "place_why": "{place_why_hint}",\n'
        '        "text": ["画面里所有看得清的字，原样抄：招牌、横幅、号码布、屏幕标题、票据、包装"],\n'
        '        "numbers": ["号码布号、车牌、门牌、航班、房号、电话、价格、比分、成绩，注明是什么，如 号码布 A1023"],\n'
        '        "address": "看得到的完整地址，没有写空",\n'
        '        "people": [{"where": "在画面哪里", "look": "看得见的样子：大概年龄段、发型、眼镜、胡子、体型、衣服颜色款式、配饰", "doing": "在做什么", "face": "表情", "name": "只有画面里的字写明了名字（名牌、号码布、字幕）才写，否则写空", "is_main": true或false}],\n'
        '        "count": "总人数，数不清写大约",\n'
        '        "objects": ["重要物件、品牌、型号、食物、交通工具、奖牌证书"],\n'
        '        "time_hint": "早上、中午、傍晚、夜里，和看得出的节日、天气",\n'
        f'        "event": "{event_hint}",\n'
        '        "use": "适合当什么：封面、配图、空镜、过场、纪念、资料",\n'
        '        "note": "别的值得记的"\n'
        '      }\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        "要求：`startMs`、`endMs`、`bestMs` 都是整数毫秒，`startMs <= bestMs <= endMs`；"
        "`segments` 严格从本轮范围起点覆盖到终点，不留缝、不重叠、每段不超过 120000 毫秒。"
        f"只有 `tier` 为 `删除` 时才允许 `flaw` 不是 `无`；能修的写 `fix` 且不判 `删除`（`删除` 时 `fix` 写 `无`）；"
        f"`tier` 为 `完美` 时 `hit` 必须填写六条之一（{hits_text}），不按比例限制「完美」段数；"
        "`rule` 必须是上面规矩中存在的编号。"
        "每段的 `info` 里能写的都写全，宁多勿漏；没有的列表写 []，没有的文字写空字符串。看脸猜是谁不算数，只按画面里的字写名字。外貌只写看得见的，不评价美丑。"
        "屏幕、证件、银行卡上的密码、验证码、完整身份证号和卡号不抄，写「有证件」这类就行。"
        "写完核对 `sheets` 条数和 `清单.csv` 一致，最后只回复共切几段、四档各几段。\n"
    )


def _load_notes(notes_path: Path) -> dict[str, dict[str, str]]:
    path = Path(notes_path)
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(path)
    raw = json.loads(path.read_bytes().decode("utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("notes must be a JSON object")
    parsed: dict[str, dict[str, str]] = {}
    for rid, entry in raw.items():
        if not isinstance(rid, str) or not isinstance(entry, dict):
            raise ValueError(f"invalid note entry: {rid!r}")
        quote = entry.get("quote", "")
        source = entry.get("from", "")
        if not isinstance(quote, str) or not isinstance(source, str):
            raise ValueError(f"invalid note fields for {rid!r}")
        parsed[rid] = {"quote": quote, "from": source}
    return parsed


def render_html(
    out_path: Path | None = None,
    tokens_path: Path | None = None,
    *,
    rules_path: Path | None = None,
    notes_path: Path | None = None,
    token_css: str | None = None,
) -> tuple[str, JsonRecord]:
    book = load_rulebook(rules_path)
    notes = _load_notes(notes_path) if notes_path is not None else None
    esc = html.escape
    tier_map = {t["id"]: t["name"] for t in book["tiers"]}
    rules = [r for g in book["groups"] for r in g["rules"]]
    user = sum(r["by"] == "user" for r in rules)

    def _rule_html(r: JsonRecord) -> str:
        stamp = f'<span class="tier {r["tier"]} ty-body">{tier_map[r["tier"]]}</span>' if r.get("tier") else ""
        head_inner = (
            f'<span class="no ty-body">{r["id"]}</span><span class="m">'
            f'<span class="ty-row-title">{esc(r["title"])}</span><span class="soft ty-body">{esc(r["body"])}</span>'
            f'<span class="tags">{stamp}<span class="by {r["by"]} ty-body">{BY[r["by"]]}</span></span></span>'
        )
        src = ""
        if notes is not None:
            if r["by"] == "ai":
                src = "<dt>来历</dt><dd>你没说过，AI 补的。不同意就改。</dd>"
            else:
                note = notes.get(r["id"])
                quote = note.get("quote", "") if note else ""
                source = note.get("from", "") if note else ""
                if quote:
                    head = "你的原话" if r["by"] == "user" else "以前的文档里"
                    where = f"{esc(source)}，" if (r["by"] != "user" and source) else ""
                    src = f'<dt>{head}</dt><dd>「{esc(quote)}」<br><span class="soft">{where}{r["date"]}</span></dd>'
        if src:
            return (
                f'<details class="rule" id="{r["id"]}" data-design-component="RuleRow">'
                f'<summary>{head_inner}</summary><dl class="ty-body">{src}</dl></details>'
            )
        return (
            f'<div class="rule" id="{r["id"]}" data-design-component="RuleRow">'
            f'<div class="rule-head">{head_inner}</div></div>'
        )

    asks = "".join(
        f'<div><span class="ty-row-title">{esc(a["title"])}</span><span class="ty-body">{esc(a["why"])}{esc(a["advice"])}</span><a class="ty-body" href="#{a["rule"]}">看 {a["rule"]}</a></div>'
        for a in book["asks"]
    )
    ask_block = f'<section><h2 class="ty-secondary-page-title">等你定</h2><div class="ask">{asks}</div></section>\n' if asks else ""
    steps = [
        ("AI 照这本规矩判", "照片和视频都先判完，盖上章。"),
        ("你改错的，说一句为什么", "交了以后，没改的算你认可。"),
        ("改判攒成新规矩", "写进这本，标上你的原话和日期。"),
        ("先考再用", "拿考卷比一遍，比旧的差就不换。"),
    ]
    flow = "".join(
        f'<li><span class="m"><span class="ty-row-title">{a}</span><span class="soft ty-body">{b}</span></span></li>'
        for a, b in steps
    )
    groups = "".join(
        f'<section><h2 class="ty-secondary-page-title">{g["name"]}<small class="ty-body">{len(g["rules"])} 条</small></h2>{"".join(map(_rule_html, g["rules"]))}</section>'
        for g in book["groups"]
    )
    four = "".join(
        f'<div><span class="tier {t["id"]} ty-body">{t["name"]}</span><span class="m"><span class="ty-body">{esc(t["how"])}</span><span class="ty-row-title">{esc(t["to"])}</span></span></div>'
        for t in book["tiers"]
    )
    log = "".join(
        f'<div><span class="soft ty-body">{x["date"]}</span><span class="ty-body">{esc(x["text"].format(total=len(rules), user=user))}</span></div>'
        for x in book["log"]
    )
    if token_css is None:
        if tokens_path is None:
            token = ""
        else:
            match = re.search(
                r"<style>(/\* GENERATED BY compile_typography.*?)</style>",
                Path(tokens_path).read_text(encoding="utf-8"),
                re.S,
            )
            if match is None:
                raise ValueError("typography token block not found")
            token = match.group(1)
    else:
        token = token_css

    header_meta = (
        f'第 {book["edition"]} 版，{len(rules)} 条，{user} 条有你的原话。点开能看来历。'
        if notes is not None
        else f'第 {book["edition"]} 版，{len(rules)} 条，{user} 条是你定的。'
    )
    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>判片规矩</title>
<meta name="description" content="AI 照这本判照片和视频，你改哪条它就改哪条">
<style>{token}</style>
<style>{_CSS}</style>
</head>
<body data-design-state="normal">
<main>
<header><h1 class="ty-page-title">判片规矩</h1><p class="soft ty-body">{header_meta}</p><p class="soft ty-body">{book["status"]}。</p><div class="four">{four}</div></header>
{ask_block}<section><h2 class="ty-secondary-page-title">规矩怎么变</h2><ol class="flow">{flow}</ol>
<div class="reply ty-body"><span class="ty-row-title">想改哪条，直接回我编号</span><span>比如：<b>删1 加一种，路人乱入的也删</b></span></div></section>
{groups}
<section><h2 class="ty-secondary-page-title">改过什么</h2><div class="list">{log}</div></section>
</main>
<script>const go=()=>{{const d=document.getElementById(decodeURIComponent(location.hash.slice(1)));if(d&&d.tagName==='DETAILS')d.open=true}};addEventListener('hashchange',go);go()</script>
</body>
</html>
"""
    if out_path is not None:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        scripts_dir = str(Path(__file__).resolve().parents[2])
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from atomic_write import atomic_write_text

        atomic_write_text(out_path, doc)
    summary = {"total": len(rules), "by": {v: sum(r["by"] == k for r in rules) for k, v in BY.items()}}
    return doc, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="render.py",
        usage="render.py <输出 index.html> <令牌来源页面> [--notes <路径>]",
    )
    parser.add_argument("out_path", type=Path)
    parser.add_argument("tokens_path", type=Path)
    parser.add_argument("--notes", dest="notes_path", type=Path, default=None)
    ns = parser.parse_args(argv)
    try:
        _, summary = render_html(ns.out_path, ns.tokens_path, notes_path=ns.notes_path)
    except (ValueError, FileNotFoundError, json.JSONDecodeError) as exc:
        raise SystemExit(str(exc)) from exc
    print(summary["total"], "条，来历：", summary["by"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


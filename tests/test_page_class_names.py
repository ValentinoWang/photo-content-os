"""Guard against legacy CSS top-level single class names leaking into new Studio JS pages/UI.

Scans the 6 legacy stylesheets loaded by studio/static/index.html alongside new pages:
  - review.css, review-cut.css, workflow.css, direct.css, direct-rescript.css, direct-shot-detail.css

Recognizes class usage in studio/static/pages/*.js and studio/static/ui/*.js:
  - class="..." / class='...' (including quoted literals inside ${...} interpolations)
  - .className = ...
  - .classList.add/toggle/remove/replace(...)
  - el('tag', ...)
  - .setAttribute('class', ...)

Known unresolvable dynamic forms (not statically expanded):
  - class/className built from variables, helper return values, or object maps (e.g. cls = cond ? x : y).
  - Template expressions calling functions whose return strings are defined elsewhere.
"""
from __future__ import annotations

import bisect
import re
import unittest
from pathlib import Path

SYSTEM = Path(__file__).resolve().parents[1]
STATIC_DIR = SYSTEM / "studio" / "static"

LEGACY_CSS_FILES = (
    "review.css",
    "review-cut.css",
    "workflow.css",
    "direct.css",
    "direct-rescript.css",
    "direct-shot-detail.css",
)

# Existing collisions checked against live pages/drafts. This list may ONLY shrink.
ALLOWED_COLLISIONS: dict[tuple[str, str], str] = {
    ("studio/static/pages/film.js", "crumb"): "局部 .desk-film .crumb 已覆写间距颜色，悬停色一致",
    ("studio/static/pages/film.js", "ic"): "全站共用图标类名，各处按容器设宽高",
    ("studio/static/pages/inbox-ask.js", "ic"): "全站共用图标类名；F34 修改中，仅记名单",
    ("studio/static/pages/inbox-cut.js", "ic"): "全站共用图标类名；F34 修改中，仅记名单",
    ("studio/static/pages/inbox-done.js", "ic"): "全站共用图标类名；F34 修改中，仅记名单",
    ("studio/static/pages/inbox-put.js", "ic"): "全站共用图标类名；F34 修改中，仅记名单",
    ("studio/static/pages/inbox-put.js", "tag"): "F34 修改中，仅记名单不改",
    ("studio/static/pages/inbox.js", "ic"): "全站共用图标类名；F34 修改中，仅记名单",
    ("studio/static/pages/script.js", "ic"): "全站共用图标类名；S16 修改中，仅记名单",
    ("studio/static/pages/settings-device.js", "toast"): "复用外壳 #toast 节点，旧规则仅限 .toast .link",
    ("studio/static/pages/settings.js", "step"): "内部用 button/output，不命中旧规则的 .step b/span",
    ("studio/static/pages/settings.js", "toast"): "复用外壳 #toast 节点，旧规则仅限 .toast .link",
    ("studio/static/ui/approval.js", "ic"): "全站共用图标类名，各处按容器设宽高",
    ("studio/static/ui/clipview.js", "stage"): "保留以兼容 inbox-peek.js；已显式重置 width/max-width/aspect-ratio",
    ("studio/static/ui/sayline.js", "chips"): "已在 styles.css 的 .air.chips 显式重置 display 与 margin-top:0",
    ("studio/static/ui/sayline.js", "ic"): "全站共用图标类名，各处按容器设宽高",
    ("studio/static/ui/sayline.js", "tag"): "styles.css 的 .aichips .tag 已显式覆写边框与底色",
    ("studio/static/ui/scriptframe.js", "crumb"): "S16 修改中，仅记名单不改",
    ("studio/static/ui/scriptframe.js", "ic"): "全站共用图标类名；S16 修改中，仅记名单",
    ("studio/static/ui/scriptframe.js", "link"): "S16 修改中，仅记名单不改",
    ("studio/static/ui/scriptframe.js", "sb"): "S16 修改中，仅记名单不改",
    ("studio/static/ui/scriptframe.js", "steps"): "S16 修改中，仅记名单不改",
    ("studio/static/ui/scriptframe.js", "tag"): "S16 修改中，仅记名单不改",
    ("studio/static/ui/scriptframe.js", "toast"): "复用外壳 #toast 节点；S16 修改中，仅记名单",
    ("studio/static/ui/scriptframe.js", "todo"): "S16 修改中，仅记名单不改",
}

MAX_ALLOWED_COLLISIONS = 30

_IDENT_RE = re.compile(r"^[A-Za-z_-][A-Za-z0-9_-]*$")
_LEFTMOST_CLASS_RE = re.compile(r"^\.([A-Za-z_-][A-Za-z0-9_-]*)([^\s>+~]*)")
_INTERP_RE = re.compile(r"\$\{([^}]*)\}")
_QUOTED_RE = re.compile(r"(['\"`])((?:\\.|(?!\1).)*?)\1", re.S)


def strip_css_comments(text: str) -> str:
    out: list[str] = []
    i = 0
    n = len(text)
    in_str: str | None = None
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
        elif ch in ("'", '"'):
            in_str = ch
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                out.append("".join("\n" if c == "\n" else " " for c in text[i:]))
                break
            out.append("".join("\n" if c == "\n" else " " for c in text[i:end + 2]))
            i = end + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def split_top_level(s: str, sep: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    dp = db = 0
    in_str: str | None = None
    i = 0
    while i < len(s):
        ch = s[i]
        if in_str:
            buf.append(ch)
            if ch == "\\" and i + 1 < len(s):
                buf.append(s[i + 1])
                i += 2
                continue
            if ch == in_str:
                in_str = None
        else:
            if ch in ("'", '"'):
                in_str = ch
            elif ch == "(":
                dp += 1
            elif ch == ")":
                dp = max(0, dp - 1)
            elif ch == "[":
                db += 1
            elif ch == "]":
                db = max(0, db - 1)
            elif ch == sep and dp == 0 and db == 0:
                parts.append("".join(buf))
                buf = []
                i += 1
                continue
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def extract_legacy_single_classes(css_text: str, filename: str) -> dict[str, list[tuple[str, int, str]]]:
    """Return {class_name: [(css_file, line_no, selector_with_context), ...]}."""
    cleaned = strip_css_comments(css_text)
    line_starts = [0] + [m.end() for m in re.finditer(r"\n", cleaned)]

    def lineno(pos: int) -> int:
        return bisect.bisect_right(line_starts, pos)

    found: dict[str, list[tuple[str, int, str]]] = {}

    def walk(start: int, end: int, ctx: str = "") -> None:
        i = start
        while i < end:
            while i < end and cleaned[i].isspace():
                i += 1
            if i >= end:
                break
            p_start = i
            dp = db = 0
            in_str: str | None = None
            while i < end:
                ch = cleaned[i]
                if in_str:
                    if ch == "\\":
                        i += 2
                        continue
                    if ch == in_str:
                        in_str = None
                else:
                    if ch in ("'", '"'):
                        in_str = ch
                    elif ch == "(":
                        dp += 1
                    elif ch == ")":
                        dp = max(0, dp - 1)
                    elif ch == "[":
                        db += 1
                    elif ch == "]":
                        db = max(0, db - 1)
                    elif dp == 0 and db == 0 and ch in "{;":
                        break
                i += 1
            if i >= end:
                break
            prelude = cleaned[p_start:i].strip()
            if cleaned[i] == ";":
                i += 1
                continue
            b_start = i + 1
            depth = 1
            j = b_start
            in_str = None
            while j < end and depth > 0:
                ch = cleaned[j]
                if in_str:
                    if ch == "\\":
                        j += 2
                        continue
                    if ch == in_str:
                        in_str = None
                else:
                    if ch in ("'", '"'):
                        in_str = ch
                    elif ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                j += 1
            b_end = j - 1
            if prelude.startswith("@"):
                if prelude.lower().startswith(("@media", "@supports", "@layer", "@container", "@scope")):
                    next_ctx = f"{ctx} > {prelude}" if ctx else prelude
                    walk(b_start, b_end, next_ctx)
            else:
                for sel in split_top_level(prelude, ","):
                    s = sel.strip()
                    m = _LEFTMOST_CLASS_RE.match(s)
                    if not m:
                        continue
                    cls, extra = m.group(1), m.group(2)
                    # Only bare single-class leftmost selectors (allow pseudo-classes/elements like :hover).
                    if "." in extra or "#" in extra or "[" in extra:
                        continue
                    label = f"{ctx} | {s}" if ctx else s
                    found.setdefault(cls, []).append((filename, lineno(p_start), label))
            i = j

    walk(0, len(cleaned))
    return found


def _collect_tokens_from_expr(raw: str, classes: set[str]) -> None:
    for interp in _INTERP_RE.findall(raw):
        for qm in re.finditer(r"(['\"])([^'\"]+)\1", interp):
            for tok in qm.group(2).split():
                if _IDENT_RE.match(tok):
                    classes.add(tok)
    static = _INTERP_RE.sub(" ", raw)
    for tok in static.split():
        if _IDENT_RE.match(tok):
            classes.add(tok)


def extract_js_class_names(js_text: str) -> set[str]:
    classes: set[str] = set()
    # class="..." / class='...'
    for m in re.finditer(r"""\bclass\s*=\s*(['"])((?:\\.|(?!\1).)*?)\1""", js_text, re.S):
        _collect_tokens_from_expr(m.group(2), classes)
    # .className = ...
    for m in re.finditer(r"\.className\s*=\s*([^\n;]+)", js_text):
        for sm in _QUOTED_RE.finditer(m.group(1)):
            _collect_tokens_from_expr(sm.group(2), classes)
    # .classList.add/toggle/remove/replace(...)
    for m in re.finditer(r"\.classList\.(?:add|toggle|remove|replace)\(([^)]*)\)", js_text):
        for sm in _QUOTED_RE.finditer(m.group(1)):
            _collect_tokens_from_expr(sm.group(2), classes)
    # el('tag', 'cls ...')
    for m in re.finditer(r"\bel\(\s*(['\"])[a-zA-Z0-9-]+\1\s*,\s*([^,\)]+)", js_text):
        for sm in _QUOTED_RE.finditer(m.group(2)):
            _collect_tokens_from_expr(sm.group(2), classes)
    # .setAttribute('class', ...)
    for m in re.finditer(r"\.setAttribute\(\s*(['\"])class\1\s*,\s*([^\)]+)\)", js_text):
        for sm in _QUOTED_RE.finditer(m.group(2)):
            _collect_tokens_from_expr(sm.group(2), classes)
    return classes


def suggest_prefix(rel_path: str) -> str:
    stem = Path(rel_path).stem
    return re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-") or "page"


def load_legacy_map(static_dir: Path = STATIC_DIR) -> dict[str, list[tuple[str, int, str]]]:
    legacy: dict[str, list[tuple[str, int, str]]] = {}
    for fn in LEGACY_CSS_FILES:
        text = (static_dir / fn).read_text(encoding="utf-8")
        for cls, hits in extract_legacy_single_classes(text, fn).items():
            legacy.setdefault(cls, []).extend(hits)
    return legacy


def find_collisions(
    legacy_map: dict[str, list[tuple[str, int, str]]],
    js_files: list[tuple[str, str]],
) -> dict[tuple[str, str], tuple[str, int, str]]:
    found: dict[tuple[str, str], tuple[str, int, str]] = {}
    for rel_path, text in js_files:
        for cls in sorted(extract_js_class_names(text)):
            if cls in legacy_map:
                found[(rel_path, cls)] = legacy_map[cls][0]
    return found


def format_collision_error(rel_path: str, cls: str, css_hit: tuple[str, int, str]) -> str:
    css_file, line_no, selector = css_hit
    prefix = suggest_prefix(rel_path)
    return (
        f"页面 {rel_path} 的类名 .{cls} 撞上了 {css_file}:{line_no}（{selector}）；"
        f"请改成带页面前缀的名字，例如 .{prefix}-{cls}。"
    )


class PageClassNameCollisionTests(unittest.TestCase):
    def test_extractor_handles_scoped_and_nested_rules(self):
        sample_css = """
        .flow { color: red; }
        .prog i { width: 10px; }
        .tag:hover { opacity: .8; }
        .dv-direct .flow { color: blue; }
        .card.active { border: 1px solid; }
        @media (max-width: 760px) {
          .mobile-only { display: block; }
          .dv-direct .inner { display: none; }
        }
        @supports (display: grid) {
          .grid-box { display: grid; }
        }
        """
        found = extract_legacy_single_classes(sample_css, "review.css")
        self.assertIn("flow", found)
        self.assertEqual(len(found["flow"]), 1, "scoped .dv-direct .flow must not add flow")
        self.assertIn("prog", found)
        self.assertIn("tag", found)
        self.assertIn("mobile-only", found)
        self.assertIn("grid-box", found)
        self.assertNotIn("inner", found)
        self.assertNotIn("card", found)

        sample_js = """
        const a = `<div class="flow ${ok ? 'prog' : ''}"></div>`;
        node.className = "tag";
        node.classList.add("mobile-only");
        const b = el('div', `grid-box`);
        """
        names = extract_js_class_names(sample_js)
        for expected in ("flow", "prog", "tag", "mobile-only", "grid-box"):
            self.assertIn(expected, names)

        msg = format_collision_error("studio/static/pages/home.js", "flow", found["flow"][0])
        self.assertIn("studio/static/pages/home.js", msg)
        self.assertIn(".flow", msg)
        self.assertIn("review.css:", msg)
        self.assertIn(".home-flow", msg)

    def test_no_unexpected_or_stale_legacy_class_collisions(self):
        legacy_map = load_legacy_map()
        js_paths = sorted(
            list((STATIC_DIR / "pages").glob("*.js")) + list((STATIC_DIR / "ui").glob("*.js"))
        )
        js_files = [
            (p.relative_to(SYSTEM).as_posix(), p.read_text(encoding="utf-8"))
            for p in js_paths
        ]
        actual = find_collisions(legacy_map, js_files)
        allowed_keys = set(ALLOWED_COLLISIONS)

        self.assertLessEqual(
            len(ALLOWED_COLLISIONS),
            MAX_ALLOWED_COLLISIONS,
            f"ALLOWED_COLLISIONS 名单只许少不许多（当前 {len(ALLOWED_COLLISIONS)} > 上限 {MAX_ALLOWED_COLLISIONS}）",
        )

        unexpected = sorted(set(actual) - allowed_keys)
        if unexpected:
            lines = [format_collision_error(rel, cls, actual[(rel, cls)]) for rel, cls in unexpected]
            self.fail("发现新的旧样式撞名：\n" + "\n".join(lines))

        stale = sorted(allowed_keys - set(actual))
        if stale:
            items = ", ".join(f"{rel} .{cls}" for rel, cls in stale)
            self.fail(f"ALLOWED_COLLISIONS 名单里这些项已经不撞了，请删掉：{items}")

    def test_no_inline_style_attributes_in_pages_and_ui(self):
        inline_style_re = re.compile(r"""(?<![A-Za-z0-9_-])style\s*=\s*(?:"[^"]*"|'[^']*'|`[^`]*`)""")
        # Sanity check: pattern catches inline attributes and ignores element.style assignments.
        self.assertTrue(inline_style_re.search('<i style="height:40%"></i>'))
        self.assertTrue(inline_style_re.search("<span style='width:10%'></span>"))
        self.assertFalse(inline_style_re.search("node.style.setProperty('width', '10%')"))

        js_paths = sorted(
            list((STATIC_DIR / "pages").glob("*.js")) + list((STATIC_DIR / "ui").glob("*.js"))
        )
        hits: list[str] = []
        for path in js_paths:
            rel = path.relative_to(SYSTEM).as_posix()
            text = path.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), start=1):
                stripped = line.lstrip()
                if stripped.startswith("//") or stripped.startswith("*"):
                    continue
                if inline_style_re.search(line):
                    hits.append(f"{rel}:{lineno}: {line.strip()[:120]}")
        if hits:
            self.fail("发现会被 style-src 'self' 拦掉的内联 style= 属性：\n" + "\n".join(hits))

    def test_with_frame_width_shared_in_desk(self):
        desk_js = (STATIC_DIR / "ui" / "desk.js").read_text(encoding="utf-8")
        self.assertIn("export function withFrameWidth(", desk_js)
        for rel in ("studio/static/pages/inbox.js", "studio/static/pages/inbox-peek.js"):
            js = (SYSTEM / rel).read_text(encoding="utf-8")
            self.assertNotIn("function withFrameWidth(", js, f"{rel} 不应重复定义 withFrameWidth")
            self.assertIn("withFrameWidth", js)
            self.assertRegex(js, r"import\s*\{[^}]*\bwithFrameWidth\b[^}]*\}\s*from\s*'/ui/desk\.js'")

    def test_projects_pick_omits_empty_dropped_path(self):
        projects_js = (STATIC_DIR / "pages" / "projects.js").read_text(encoding="utf-8")
        self.assertNotIn("ctx.run('folders.pick',{droppedPath}", projects_js)
        self.assertRegex(
            projects_js,
            r"ctx\.run\(\s*'folders\.pick'\s*,\s*droppedPath\s*\?\s*\{droppedPath\}\s*:\s*\{\}",
        )


if __name__ == "__main__":
    unittest.main()

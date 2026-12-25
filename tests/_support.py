"""Shared helper for tests that load a script under scripts/
as a module via importlib, instead of each test file re-implementing the
same spec_from_file_location / module_from_spec / exec_module triple.

This module is local to the photo-content-os repo's own test suite. The
openclaw-media repo has its own independent sibling helper (also named
``_support.py``, under openclaw-tag-router/tests/); the two are not shared
across repos.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"

# Scripts are loaded by file path below, so sibling imports need the same
# module-search root that direct script execution receives from Python.
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def load_script(
    filename_or_name: str,
    module_name: str | None = None,
    *,
    register: bool = False,
) -> ModuleType:
    filename = filename_or_name if filename_or_name.endswith(".py") else f"{filename_or_name}.py"
    name = module_name or Path(filename).stem
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    if register:
        sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


TAP_HEIGHT_JS = r"""
function tapHeight(el) {
  if (!el || typeof el.getBoundingClientRect !== 'function') return 0;
  const scrollers = [];
  for (let p = el.parentElement; p; p = p.parentElement) {
    const cs = getComputedStyle(p);
    if (/(auto|scroll|overlay)/.test(cs.overflowY) && p.scrollHeight > p.clientHeight + 1) {
      scrollers.push({node: p, top: p.scrollTop, left: p.scrollLeft});
    }
  }
  const winX = window.scrollX;
  const winY = window.scrollY;
  const owns = hit => Boolean(hit && (hit === el || el.contains(hit)));
  const isOverlay = node => {
    for (let cur = node; cur && cur !== document.documentElement; cur = cur.parentElement) {
      if (cur === el || cur.contains(el)) return false;
      const pos = getComputedStyle(cur).position;
      if (pos === 'fixed' || pos === 'sticky') return true;
    }
    return false;
  };
  const measureOnce = () => {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return {h: 0, blocked: true};
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    if (cx < 0 || cx >= window.innerWidth || cy < 0 || cy >= window.innerHeight) {
      return {h: 0, blocked: true};
    }
    const hits = y => y >= 0 && y < window.innerHeight && owns(document.elementFromPoint(cx, y));
    if (!hits(cy)) return {h: 0, blocked: true};
    let top = cy;
    while (top - 0.5 >= 0 && cy - top < 200 && hits(top - 0.5)) top -= 0.5;
    let bot = cy;
    while (bot + 0.5 < window.innerHeight && bot - cy < 200 && hits(bot + 0.5)) bot += 0.5;
    const h = Math.round((bot - top) * 10) / 10;
    const topBlocked = top - 0.5 < 0 || isOverlay(document.elementFromPoint(cx, top - 0.5));
    const botBlocked = bot + 0.5 >= window.innerHeight || isOverlay(document.elementFromPoint(cx, bot + 0.5));
    return {h, blocked: topBlocked || botBlocked};
  };
  try {
    let best = measureOnce().h;
    el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
    const primary = scrollers[0]?.node || document.scrollingElement;
    const centerTop = primary ? primary.scrollTop : window.scrollY;
    let res = measureOnce();
    if (res.h > best) best = res.h;
    if (res.blocked || best < 40) {
      for (const block of ['start', 'end', 'nearest']) {
        el.scrollIntoView({block, inline: 'center', behavior: 'instant'});
        const cur = measureOnce();
        if (cur.h > best) best = cur.h;
      }
      const candidates = [0, -240, -160, -100, -50, 50, 100, 160, 240];
      for (const delta of candidates) {
        const nextTop = delta === 0 ? 0 : Math.max(0, centerTop + delta);
        if (primary) primary.scrollTop = nextTop;
        else window.scrollTo(winX, nextTop);
        const cur = measureOnce();
        if (cur.h > best) best = cur.h;
      }
      if (primary) {
        primary.scrollTop = primary.scrollHeight;
        const cur = measureOnce();
        if (cur.h > best) best = cur.h;
      }
    }
    return best;
  } finally {
    for (const s of scrollers) {
      s.node.scrollTop = s.top;
      s.node.scrollLeft = s.left;
    }
    window.scrollTo(winX, winY);
  }
}
"""


# Every visible phone control whose touch area is under 40px tall. ``skip`` is a CSS selector for things that are not buttons
# to press, such as segments on a timeline. A checkbox or text box counts through the label around it.
SHORT_TAPS_JS = TAP_HEIGHT_JS + r"""
function shortTaps(skip) {
  const found = [];
  const wanted = 'button, a[href], summary, select, textarea, input:not([type=hidden]), [role="switch"]';
  for (const el of document.querySelectorAll(wanted)) {
    if (el.disabled || (skip && el.matches(skip))) continue;
    const target = el.matches('input, select, textarea') ? (el.closest('label') || el) : el;
    if (!target.checkVisibility({contentVisibilityAuto: true, opacityProperty: true, visibilityProperty: true})) continue;
    const box = target.getBoundingClientRect();
    if (box.width < 4 || box.height < 4) continue;
    const tap = tapHeight(target);
    if (tap < 40) {
      found.push({
        tap,
        seen: `${Math.round(box.width)}x${Math.round(box.height)}`,
        text: (el.innerText || el.getAttribute('aria-label') || el.placeholder || '').replace(/\s+/g, ' ').trim().slice(0, 30),
        cls: String(el.className || '').trim().slice(0, 60),
      });
    }
  }
  return found;
}
"""


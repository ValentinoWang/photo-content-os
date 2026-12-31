"""Pure functions for segment splitting, stable IDs, three-way merges, and diff runs."""
from __future__ import annotations


import copy
import difflib
import secrets
from typing import Any, Callable, Sequence

from studio.script_sheet.constants import CHARS_PER_SECOND, SEGMENT_ID_BYTES, SEGMENT_ID_PREFIX
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord



def _make_id(used: set[str], id_factory: Callable[[], str] | None = None) -> str:
    while True:
        candidate = id_factory() if id_factory is not None else f"{SEGMENT_ID_PREFIX}{secrets.token_hex(SEGMENT_ID_BYTES)}"
        if candidate and candidate not in used:
            used.add(candidate)
            return candidate


def split_blocks(blocks: Sequence[JsonRecord]) -> list[JsonRecord]:
    """Split legacy multi-line blocks into one segment per non-empty line.

    The first segment in a block keeps the block's id and title; subsequent lines
    get `<block_id>~2`, `<block_id>~3`, ... with an empty title.
    """
    segments: list[dict[str, Any]] = []
    used: set[str] = set()
    for block in blocks:
        block_id = str(block.get("id") or "")
        title = str(block.get("title") or "")
        locked = bool(block.get("locked", False))
        lines = [line.strip() for line in str(block.get("body") or "").splitlines() if line.strip()]
        if not lines:
            if locked and block_id:
                used.add(block_id)
                segments.append({"id": block_id, "title": title, "text": "", "locked": True})
            continue
        for index, line in enumerate(lines, 1):
            if index == 1 and block_id not in used:
                seg_id = block_id
            else:
                suffix = index
                seg_id = f"{block_id}~{suffix}"
                while seg_id in used:
                    suffix += 1
                    seg_id = f"{block_id}~{suffix}"
            used.add(seg_id)
            segments.append({
                "id": seg_id,
                "title": title if index == 1 else "",
                "text": line,
                "locked": locked,
            })
    return segments


def segments_to_blocks(segments: Sequence[JsonRecord]) -> list[JsonRecord]:
    """Convert segment dicts into project_store block dicts (IDs stay out of body)."""
    return [
        {
            "id": str(seg["id"]),
            "title": str(seg.get("title") or ""),
            "body": str(seg.get("text") or "").strip(),
            "locked": bool(seg.get("locked", False)),
        }
        for seg in segments
    ]


def carry_ids(
    old: Sequence[JsonRecord],
    texts: Sequence[str],
    *,
    id_factory: Callable[[], str] | None = None,
) -> list[JsonRecord]:
    """Carry segment IDs across a whole-document rewrite.

    Unchanged lines keep their IDs. A single replaced line whose preceding and
    following neighbors are unchanged also keeps its ID. Everything else gets a
    new `sg_` + 10 random hex chars ID.
    """
    old_list = [dict(seg) for seg in old]
    old_texts = [str(seg.get("text") or "").strip() for seg in old_list]
    new_texts = [str(text or "").strip() for text in texts]
    used: set[str] = {str(seg["id"]) for seg in old_list if seg.get("id")}
    assigned: list[dict[str, Any] | None] = [None] * len(new_texts)

    matcher = difflib.SequenceMatcher(a=old_texts, b=new_texts, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(j2 - j1):
                src = old_list[i1 + offset]
                assigned[j1 + offset] = {
                    "id": str(src["id"]),
                    "title": str(src.get("title") or ""),
                    "text": new_texts[j1 + offset],
                    "locked": bool(src.get("locked", False)),
                }
        elif tag == "replace" and (i2 - i1) == 1 and (j2 - j1) == 1:
            src = old_list[i1]
            assigned[j1] = {
                "id": str(src["id"]),
                "title": str(src.get("title") or ""),
                "text": new_texts[j1],
                "locked": bool(src.get("locked", False)),
            }

    result: list[dict[str, Any]] = []
    for idx, item in enumerate(assigned):
        if item is not None:
            result.append(item)
        else:
            result.append({
                "id": _make_id(used, id_factory),
                "title": "",
                "text": new_texts[idx],
                "locked": False,
            })
    return result


def _find_index(segments: Sequence[JsonRecord], seg_id: str) -> int:
    for idx, seg in enumerate(segments):
        if seg["id"] == seg_id:
            return idx
    return -1


def _insert_position(
    base: Sequence[JsonRecord],
    result: Sequence[JsonRecord],
    after: str,
) -> int:
    if not after:
        return 0
    idx = _find_index(result, after)
    if idx >= 0:
        return idx + 1
    base_idx = _find_index(base, after)
    if base_idx >= 0:
        for cursor in range(base_idx - 1, -1, -1):
            prev_idx = _find_index(result, str(base[cursor]["id"]))
            if prev_idx >= 0:
                return prev_idx + 1
        return 0
    return len(result)


def merge_changes(
    base: Sequence[JsonRecord],
    now: Sequence[JsonRecord],
    changes: Sequence[JsonRecord],
    *,
    id_factory: Callable[[], str] | None = None,
) -> tuple[list[JsonRecord], list[JsonRecord]]:
    """Three-way merge `changes` (made against `base`) onto `now`.

    Supported change entries:
    - `{"id": seg_id, "text": new_text}` (optional `"was"`)
    - `{"after": seg_id_or_empty, "text": new_text}` (optional `"id"`, `"was"`)
    - `{"id": seg_id, "drop": True}` (optional `"was"`)

    Returns `(merged_segments, clashes)` where clashes never overwrite `now`.
    """
    base_by_id = {str(s["id"]): s for s in base}
    result: list[dict[str, Any]] = [copy.deepcopy(dict(s)) for s in now]
    used: set[str] = set(base_by_id) | {str(s["id"]) for s in result}
    clashes: list[dict[str, Any]] = []
    skipped_after: dict[str, str] = {}

    def _resolve_skipped(after_id: str) -> str:
        cur = after_id
        seen: set[str] = set()
        while cur in skipped_after and cur not in seen:
            seen.add(cur)
            cur = skipped_after[cur]
        return cur

    def _apply_drop(seg_id: str, *, has_was: bool, was_text: str | None) -> None:
        now_idx = _find_index(result, seg_id)
        if now_idx < 0:
            return
        now_text = str(result[now_idx].get("text") or "").strip()
        base_seg = base_by_id.get(seg_id)
        base_text = str(base_seg.get("text") or "").strip() if base_seg is not None else None
        has_ref = has_was or (base_seg is not None)
        ref_text = was_text if has_was else base_text
        if has_ref and now_text != ref_text:
            clashes.append({
                "id": seg_id,
                "base": ref_text,
                "now": now_text,
                "mine": None,
                "reason": "edited",
            })
        else:
            result.pop(now_idx)

    for change in changes:
        if not isinstance(change, dict):
            raise ValueError("invalid_change")

        has_was = "was" in change and change.get("was") is not None
        was_text = str(change.get("was")).strip() if has_was else None

        if change.get("drop") is True:
            seg_id = str(change.get("id") or "")
            if not seg_id:
                raise ValueError("invalid_change")
            _apply_drop(seg_id, has_was=has_was, was_text=was_text)
            continue

        if "after" in change:
            after = _resolve_skipped(str(change.get("after") or ""))
            text = str(change.get("text") or "").strip()
            requested_id = change.get("id")
            existing_idx = (
                _find_index(result, requested_id)
                if isinstance(requested_id, str) and requested_id
                else -1
            )
            if existing_idx >= 0:
                if not text:
                    _apply_drop(str(requested_id), has_was=has_was, was_text=was_text)
                else:
                    now_text = str(result[existing_idx].get("text") or "").strip()
                    if text == now_text:
                        continue
                    if has_was:
                        if text == was_text:
                            continue
                        if now_text == was_text:
                            result[existing_idx]["text"] = text
                        else:
                            clashes.append({
                                "id": str(requested_id),
                                "base": was_text,
                                "now": now_text,
                                "mine": text,
                                "reason": "changed",
                            })
                    else:
                        result[existing_idx]["text"] = text
                continue
            if not text:
                if isinstance(requested_id, str) and requested_id:
                    skipped_after[requested_id] = after
                continue
            if isinstance(requested_id, str) and requested_id and requested_id not in used:
                new_id = requested_id
                used.add(new_id)
            else:
                new_id = _make_id(used, id_factory)
            pos = _insert_position(base, result, after)
            result.insert(pos, {"id": new_id, "title": "", "text": text, "locked": False})
            continue

        seg_id = str(change.get("id") or "")
        if not seg_id or "text" not in change:
            raise ValueError("invalid_change")
        mine_text = str(change.get("text") or "").strip()
        if not mine_text:
            _apply_drop(seg_id, has_was=has_was, was_text=was_text)
            continue
        base_seg = base_by_id.get(seg_id)
        base_text = str(base_seg.get("text") or "").strip() if base_seg is not None else None
        has_ref = has_was or (base_seg is not None)
        ref_text = was_text if has_was else base_text
        now_idx = _find_index(result, seg_id)
        if now_idx < 0:
            if not has_ref:
                clashes.append({
                    "id": seg_id,
                    "base": None,
                    "now": None,
                    "mine": mine_text,
                    "reason": "missing",
                })
            elif mine_text != ref_text:
                clashes.append({
                    "id": seg_id,
                    "base": ref_text,
                    "now": None,
                    "mine": mine_text,
                    "reason": "deleted",
                })
            continue

        now_text = str(result[now_idx].get("text") or "").strip()
        if mine_text == now_text:
            continue
        if has_ref and mine_text == ref_text:
            continue
        if has_ref and now_text == ref_text:
            result[now_idx]["text"] = mine_text
            continue
        clashes.append({
            "id": seg_id,
            "base": ref_text,
            "now": now_text,
            "mine": mine_text,
            "reason": "changed",
        })

    return result, clashes


def runs(old: str, new: str) -> list[JsonRecord]:
    """Split `new` into display spans marking added/replaced characters with `new: True`.

    Never returns character offsets because Python code points and JS UTF-16 lengths differ.
    """
    old_text = str(old or "")
    new_text = str(new or "")
    if not new_text:
        return []
    if old_text == new_text:
        return [{"t": new_text}]

    output: list[dict[str, Any]] = []
    matcher = difflib.SequenceMatcher(a=old_text, b=new_text, autojunk=False)
    for tag, _i1, _i2, j1, j2 in matcher.get_opcodes():
        if j1 == j2 or tag == "delete":
            continue
        chunk = new_text[j1:j2]
        is_new = tag in ("replace", "insert")
        if output and bool(output[-1].get("new")) == is_new:
            output[-1]["t"] += chunk
        elif is_new:
            output.append({"t": chunk, "new": True})
        else:
            output.append({"t": chunk})
    return output


def estimate_seconds(texts: Sequence[str]) -> float:
    """Estimate speaking duration at 5.1 characters per second (matches direct-storyboard.js)."""
    total_chars = sum(len(str(text or "").strip()) for text in texts)
    if total_chars == 0:
        return 0.0
    return round(total_chars / CHARS_PER_SECOND, 1)

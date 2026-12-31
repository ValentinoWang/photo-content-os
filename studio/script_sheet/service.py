"""Unified read/write service for script, storyboard and edit-plan sheets."""
from __future__ import annotations
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue
    from studio.server import StudioApplication


import re
from datetime import datetime
from importlib import import_module
from importlib.util import find_spec
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from studio._project_paths import ProjectStoreError
from studio.script_sheet.constants import (
    DISPLAY_TIMEZONE,
    EMPTY_SCRIPT_CODE,
    EMPTY_SCRIPT_MESSAGE,
    MAX_SEGMENTS,
    OPTIONAL_PART_MODULES,
    PAGES,
    REF_KINDS,
    SCRIPT_DOC,
)
from studio.script_sheet.segments import (
    carry_ids,
    estimate_seconds,
    merge_changes,
    runs,
    segments_to_blocks,
    split_blocks,
)

_ROLLBACK_RE = re.compile(r"^rollback_from_v(\d+)$")
_RESTORE_SEG_RE = re.compile(r"^restore_segment_v(\d+)$")
_REASON_LABELS = {
    "project_created": "建的",
    "manual_patch": "改了字",
    "save_blocks": "改了字",
    "script_draft": "改了字",
    "legacy_three_blocks": "导入的旧稿",
    "lock_split": "拆成段",
    "ai_selected_blocks": "AI 改的",
}
_STORE_STATUS = {
    "project_not_found": 404,
    "block_not_found": 404,
    "version_not_found": 404,
    "block_locked": 409,
    "version_conflict": 409,
    "revision_conflict": 409,
    "project_id_invalid": 422,
    "blocks_invalid": 422,
    "version_invalid": 422,
    "block_too_large": 422,
    "reference_invalid": 422,
    "document_invalid": 422,
}


class ScriptSheetError(Exception):
    def __init__(self, http_status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.code = code
        self.message = message


def _from_store_error(exc: ProjectStoreError) -> ScriptSheetError:
    return ScriptSheetError(_STORE_STATUS.get(exc.code, 503), exc.code, str(exc))


def _load_optional(module_name: str):
    """Return None only when the module (or its parent package) is absent.

    An installed module that fails to import raises as usual.
    """
    parts = module_name.split(".")
    for idx in range(1, len(parts) + 1):
        if find_spec(".".join(parts[:idx])) is None:
            return None
    return import_module(module_name)


def _read_at() -> str:
    return datetime.now().astimezone().replace(microsecond=0).isoformat()


def _empty_ai() -> JsonRecord:
    return {
        "state": "off",
        "askId": None,
        "targets": [],
        "payer": None,
        "via": None,
        "estimateCny": None,
        "spentCny": None,
        "dayCapCny": None,
        "daySpentCny": None,
        "openUrl": None,
        "why": None,
    }


def _empty_talk() -> JsonRecord:
    return {"earlierLabel": None, "earlier": [], "now": []}


def _version_where_by(actor: JsonValue) -> tuple[str | None, str | None]:
    raw = str(actor or "").strip()
    if not raw or raw == "system":
        return None, None
    if raw == "user":
        return "这台电脑", None
    if raw == "ai":
        return "AI", None
    if raw == "agent":
        return "agent", None
    if raw.startswith("agent:"):
        return "agent", raw.split(":", 1)[1] or None
    return raw, None


def _version_what(reason: JsonValue) -> str | None:
    raw = str(reason or "").strip()
    if not raw:
        return None
    if raw in _REASON_LABELS:
        return _REASON_LABELS[raw]
    match = _ROLLBACK_RE.match(raw)
    if match:
        return f"退回第 {match.group(1)} 版"
    seg_match = _RESTORE_SEG_RE.match(raw)
    if seg_match:
        return f"退回一段到第 {seg_match.group(1)} 版"
    return raw if any("\u4e00" <= ch <= "\u9fff" for ch in raw) else None


_TAIPEI_TZ = ZoneInfo(DISPLAY_TIMEZONE)


def _taipei_hhmm(raw: JsonValue) -> str:
    if not raw:
        return ""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return datetime.fromtimestamp(float(raw), tz=_TAIPEI_TZ).strftime("%H:%M")
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return ""
        if text.endswith("Z"):
            text = f"{text[:-1]}+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return ""
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_TAIPEI_TZ)
        return dt.astimezone(_TAIPEI_TZ).strftime("%H:%M")
    return ""


def _attach_clash_anchors(
    clashes: list[JsonRecord],
    base_segs: Sequence[Mapping[str, JsonValue]],
    now_segs: Sequence[Mapping[str, JsonValue]],
) -> list[JsonRecord]:
    now_ids = {str(s["id"]) for s in now_segs}
    out: list[dict[str, Any]] = []
    for cl in clashes:
        item = dict(cl)
        cid = str(item.get("id") or "")
        if item.get("anchor") is None and cid not in now_ids and base_segs:
            idx = next((i for i, s in enumerate(base_segs) if str(s.get("id")) == cid), -1)
            anchor = ""
            if idx >= 0:
                for cursor in range(idx - 1, -1, -1):
                    cand = str(base_segs[cursor].get("id") or "")
                    if cand in now_ids:
                        anchor = cand
                        break
            item["anchor"] = anchor
        out.append(item)
    return out


def public_clashes(
    clashes: Sequence[Mapping[str, JsonValue]],
    segments: Sequence[Mapping[str, JsonValue]],
) -> list[JsonRecord]:
    """Format internal clash entries into the unified UI shape without mutating copies."""
    index_by_id: dict[str, int] = {}
    for pos, seg in enumerate(segments, 1):
        sid = str(seg.get("id") or "")
        if sid:
            no_val = seg.get("no")
            index_by_id[sid] = int(no_val) if type(no_val) is int and no_val >= 1 else pos

    formatted: list[dict[str, Any]] = []
    for entry in clashes:
        cid = str(entry.get("id") or "")
        anchor = str(entry.get("anchor") or "")
        if cid in index_by_id:
            no = index_by_id[cid]
        elif anchor and anchor in index_by_id:
            no = index_by_id[anchor]
        else:
            no = 0
        raw_now = entry.get("now")
        raw_mine = entry.get("mine")
        desk_text = None if raw_now is None else str(raw_now)
        here_text = None if raw_mine is None else str(raw_mine)
        raw_at = entry.get("at")
        formatted.append({
            "id": cid,
            "no": no,
            "deskText": desk_text,
            "hereText": here_text,
            "deskAt": _taipei_hhmm(entry.get("deskAt") or raw_at),
            "hereAt": _taipei_hhmm(entry.get("hereAt") or raw_at),
            "reason": entry.get("reason") or "changed",
            "base": entry.get("base"),
            "now": desk_text,
            "mine": here_text,
            "anchor": anchor,
            "at": raw_at,
        })
    return formatted


def _public_segments(segments: list[JsonRecord]) -> list[JsonRecord]:
    return [
        {
            "no": idx,
            "id": seg["id"],
            "text": seg["text"],
            "locked": bool(seg.get("locked", False)),
            "proposal": None,
        }
        for idx, seg in enumerate(segments, 1)
    ]


def _default_steps(doc_version: int) -> list[dict[str, str]]:
    return [
        {"key": "script", "state": "cur", "note": f"口播稿第 {doc_version} 版"},
        {"key": "takes", "state": "todo", "note": "录好了放进来"},
        {"key": "first", "state": "todo", "note": "放好就自动剪"},
        {"key": "edit", "state": "todo", "note": "还没开始"},
        {"key": "film", "state": "todo", "note": "还没出片"},
    ]


def _steps_and_group(app: StudioApplication, project: JsonRecord, doc_version: int) -> tuple[list[dict[str, str]], str]:
    steps = _default_steps(doc_version)
    group = "其他作品"
    workspace = project.get("local_workspace") or {}
    if not workspace.get("connected") or not hasattr(app, "media_review"):
        return steps, group

    from studio.settings import work_status

    pid = project["id"]
    try:
        piece = app.media_review.piece(project)
        group = str(piece.get("group_title") or group)
        reviews: dict[str, Any] = {}
        jobs: dict[str, Any] = {}
        if piece["status"] in ("review", "partial", "running") or piece.get("pending"):
            review = reviews[pid] = app.media_review.shots(pid)
            progress = review.get("progress")
            if progress is not None:
                state = progress["status"]
                jobs[pid] = {"state": "done" if state == "complete" else state}
        cards: list[dict[str, Any]] = []
        handoffs: dict[str, Any] = {}
        if hasattr(app, "project_selection"):
            cards = app.project_selection.list_cards()
            bound = {card["projectId"] for card in cards if card.get("cardState") == "confirmed"}
            if pid in bound and hasattr(app, "video_handoff_projection"):
                handoffs[pid] = app.video_handoff_projection(pid)
        snapshot = work_status.work_status(
            {"pieces": [piece]},
            jobs,
            reviews,
            {pid: piece["versions"]},
            cards,
            asks=work_status._asks(app.store.state_dir),
            handoffs=handoffs,
        )
    except FileNotFoundError:
        return steps, group
    except ProjectStoreError as exc:
        if exc.code in ("workspace_not_found", "workspace_outside_media", "workspace_not_connected"):
            return steps, group
        raise

    matched = next(
        (work for grp in snapshot.get("groups", ()) for work in grp.get("works", ()) if work.get("projectId") == pid),
        None,
    )
    if matched is None:
        return steps, group

    step_num = int(matched.get("step") or 1)
    action = str((matched.get("next") or {}).get("action") or "")
    versions = int(matched.get("versions") or 0)
    done_notes = {1: "已挑好", 2: "已初剪", 3: "已精修", 4: f"已出 {versions} 版" if versions else "已出片"}

    if step_num >= 2:
        steps[0]["state"] = "done"
        for idx in range(1, 5):
            current_num = idx + 1
            if current_num < step_num:
                steps[idx]["state"] = "done"
                steps[idx]["note"] = done_notes[idx]
            elif current_num == step_num:
                steps[idx]["state"] = "done" if (idx == 4 and versions > 0) else "cur"
                steps[idx]["note"] = f"已出 {versions} 版" if (idx == 4 and versions > 0) else (action or steps[idx]["note"])
    return steps, group


def _public_refs(project: JsonRecord) -> list[dict[str, str]]:
    return [
        {
            "id": str(ref.get("id") or ""),
            "kind": str(ref.get("kind")) if ref.get("kind") in REF_KINDS else "link",
            "title": str(ref.get("title") or ""),
            "note": str(ref.get("note") or ""),
            "url": str(ref.get("url") or ""),
        }
        for ref in project.get("references", [])
    ]


def _changes_from_text(base: list[JsonRecord], proposed: list[JsonRecord]) -> list[JsonRecord]:
    base_ids = {seg["id"] for seg in base}
    proposed_ids = {seg["id"] for seg in proposed}
    base_map = {seg["id"]: seg["text"] for seg in base}
    changes: list[dict[str, Any]] = []
    prev_id = ""
    for seg in proposed:
        sid = seg["id"]
        if sid not in base_ids:
            changes.append({"after": prev_id, "text": seg["text"], "id": sid})
        elif seg["text"] != base_map[sid]:
            changes.append({"id": sid, "text": seg["text"]})
        prev_id = sid
    for seg in base:
        if seg["id"] not in proposed_ids:
            changes.append({"id": seg["id"], "drop": True})
    return changes


def _changed_ids(before: list[JsonRecord], after: list[JsonRecord]) -> list[str]:
    before_map = {seg["id"]: seg["text"] for seg in before}
    after_map = {seg["id"]: seg["text"] for seg in after}
    saved = [
        seg["id"] for seg in after
        if seg["id"] not in before_map or seg["text"] != before_map[seg["id"]]
    ]
    for seg in before:
        if seg["id"] not in after_map:
            saved.append(seg["id"])
    return saved


class LocalSource:
    """Project-store-backed script source for scripts written on this computer."""

    def __init__(self, app: StudioApplication, project_id: str) -> None:
        self.app = app
        self.project_id = project_id

    def _load_project(self) -> JsonRecord:
        try:
            return self.app.store.get_project(self.project_id)
        except ProjectStoreError as exc:
            raise _from_store_error(exc) from exc

    def read(self, page: str = "script") -> JsonRecord:
        project = self._load_project()
        doc = project["documents"][SCRIPT_DOC]
        doc_version = int(doc["version"])
        segments = split_blocks(doc["blocks"])
        seconds = estimate_seconds([seg["text"] for seg in segments])
        board_doc = project["documents"].get("storyboard") or {}
        board_shots = len(split_blocks(board_doc.get("blocks") or []))
        steps, group = _steps_and_group(self.app, project, doc_version)

        link = {"state": "local_only", "pending": 0, "clashes": [], "why": None, "openUrl": None}
        desk_sheet = _load_optional("studio.script_sheet.desk_sheet")
        if desk_sheet is not None and desk_sheet.is_put_pending(self.app, self.project_id):
            link["putPending"] = True
        can_edit = {"script": True, "board": True, "plan": True}

        versions = []
        for item in reversed(doc.get("history", [])):
            where, by = _version_where_by(item.get("actor"))
            versions.append({
                "version": int(item["version"]),
                "at": item.get("created_at"),
                "where": where,
                "by": by,
                "what": _version_what(item.get("reason")),
                "kept": None,
            })

        script_part = (
            {"seconds": seconds, "affects": [], "segments": _public_segments(segments), "renamed": {}}
            if page == "script"
            else None
        )

        return {
            "projectId": project["id"],
            "page": page,
            "title": str(project.get("title") or ""),
            "group": group,
            "version": doc_version,
            "readAt": _read_at(),
            "link": link,
            "canEdit": can_edit,
            "tabs": {
                "script": {"version": doc_version},
                "board": {"shots": board_shots, "missing": 0, "due": 0},
                "plan": {"seconds": seconds},
            },
            "steps": steps,
            "script": script_part,
            "board": None,
            "plan": None,
            "ai": _empty_ai(),
            "talk": _empty_talk(),
            "versions": versions,
            "finalVersion": None,
            "refs": _public_refs(project),
        }

    def save_draft(
        self,
        *,
        base_version: int,
        changes: list[JsonRecord] | None = None,
        text: str | None = None,
        actor: str = "user",
        reason: str = "script_draft",
    ) -> JsonRecord:
        if (changes is None) == (text is None):
            raise ScriptSheetError(400, "invalid_parameters", "请只传 changes 或整篇 text。")
        if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 1:
            raise ScriptSheetError(422, "version_invalid", "版本号必须是正整数。")

        for attempt in range(2):
            project = self._load_project()
            doc = project["documents"][SCRIPT_DOC]
            current_version = int(doc["version"])
            if base_version == current_version:
                base_blocks = doc["blocks"]
            else:
                entry = next((h for h in doc.get("history", []) if int(h["version"]) == base_version), None)
                if entry is None:
                    raise ScriptSheetError(409, "version_not_found", "找不到那一版稿子，请重新读取。")
                base_blocks = entry["blocks"]

            base_segs = split_blocks(base_blocks)
            now_segs = split_blocks(doc["blocks"])

            if changes is not None:
                try:
                    merged, clashes = merge_changes(base_segs, now_segs, changes)
                except ValueError as exc:
                    raise ScriptSheetError(400, "invalid_parameters", "请检查改动内容后再试。") from exc
            else:
                texts = [line.strip() for line in str(text or "").splitlines() if line.strip()]
                if base_version == current_version:
                    merged = carry_ids(now_segs, texts)
                    clashes = []
                else:
                    proposed = carry_ids(base_segs, texts)
                    derived = _changes_from_text(base_segs, proposed)
                    merged, clashes = merge_changes(base_segs, now_segs, derived)

            if not merged:
                raise ScriptSheetError(422, EMPTY_SCRIPT_CODE, EMPTY_SCRIPT_MESSAGE)
            if len(merged) > MAX_SEGMENTS:
                raise ScriptSheetError(422, "too_many_segments", "段数太多，请分成两条稿子写。")

            saved = _changed_ids(now_segs, merged)
            if not saved:
                clashes_out = public_clashes(_attach_clash_anchors(clashes, base_segs, now_segs), now_segs)
                return {
                    "version": current_version,
                    "saved": [],
                    "clashes": clashes_out,
                    "renamed": {},
                    "segments": _public_segments(now_segs),
                    "seconds": estimate_seconds([s["text"] for s in now_segs]),
                }

            try:
                updated = self.app.store.save_blocks(
                    self.project_id,
                    SCRIPT_DOC,
                    segments_to_blocks(merged),
                    base_version=current_version,
                    actor=actor,
                    reason=reason,
                )
            except ProjectStoreError as exc:
                if exc.code == "version_conflict" and attempt == 0:
                    continue
                raise _from_store_error(exc) from exc

            new_doc = updated["documents"][SCRIPT_DOC]
            final_segs = split_blocks(new_doc["blocks"])
            clashes_out = public_clashes(_attach_clash_anchors(clashes, base_segs, final_segs), final_segs)
            return {
                "version": int(new_doc["version"]),
                "saved": saved,
                "clashes": clashes_out,
                "renamed": {},
                "segments": _public_segments(final_segs),
                "seconds": estimate_seconds([s["text"] for s in final_segs]),
            }

        raise ScriptSheetError(409, "version_conflict", "稿子刚被改过，请重新读取后再试。")

    def set_lock(
        self,
        *,
        base_version: int,
        segment_id: str,
        locked: bool,
        actor: str = "user",
    ) -> JsonRecord:
        project = self._load_project()
        doc = project["documents"][SCRIPT_DOC]
        current_version = int(doc["version"])
        if base_version != current_version:
            raise ScriptSheetError(409, "version_conflict", "稿子版本已变化，请重新读取。")

        segs = split_blocks(doc["blocks"])
        if not any(seg["id"] == segment_id for seg in segs):
            raise ScriptSheetError(404, "block_not_found", "没找到这一段。")

        needs_split = not any(
            block["id"] == segment_id
            and len([ln for ln in str(block.get("body") or "").splitlines() if ln.strip()]) <= 1
            for block in doc["blocks"]
        )
        try:
            if needs_split:
                self.app.store.save_blocks(
                    self.project_id,
                    SCRIPT_DOC,
                    segments_to_blocks(segs),
                    base_version=current_version,
                    actor=actor,
                    reason="lock_split",
                )
            updated = self.app.store.set_block_lock(
                self.project_id, SCRIPT_DOC, segment_id, bool(locked), actor=actor,
            )
        except ProjectStoreError as exc:
            raise _from_store_error(exc) from exc

        new_doc = updated["documents"][SCRIPT_DOC]
        final_segs = split_blocks(new_doc["blocks"])
        return {
            "version": int(new_doc["version"]),
            "segmentId": segment_id,
            "locked": bool(locked),
            "renamed": {},
            "segments": _public_segments(final_segs),
        }

    def compare(self, *, from_version: int, to_version: int) -> JsonRecord:
        project = self._load_project()
        doc = project["documents"][SCRIPT_DOC]
        versions = {int(item["version"]): item for item in doc.get("history", [])}
        if from_version not in versions or to_version not in versions:
            raise ScriptSheetError(404, "version_not_found", "找不到要对比的版本。")
        try:
            diff_text = self.app.store.document_diff(self.project_id, SCRIPT_DOC, from_version, to_version)
        except ProjectStoreError as exc:
            raise _from_store_error(exc) from exc

        from_segs = split_blocks(versions[from_version]["blocks"])
        to_segs = split_blocks(versions[to_version]["blocks"])
        from_map = {s["id"]: s for s in from_segs}
        to_map = {s["id"]: s for s in to_segs}
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for seg in to_segs:
            sid = seg["id"]
            seen.add(sid)
            if sid not in from_map:
                rows.append({"id": sid, "status": "added", "from": None, "to": seg["text"], "runs": runs("", seg["text"])})
            elif from_map[sid]["text"] != seg["text"]:
                rows.append({
                    "id": sid,
                    "status": "changed",
                    "from": from_map[sid]["text"],
                    "to": seg["text"],
                    "runs": runs(from_map[sid]["text"], seg["text"]),
                })
            else:
                rows.append({"id": sid, "status": "same", "from": seg["text"], "to": seg["text"], "runs": []})
        for seg in from_segs:
            if seg["id"] not in seen:
                rows.append({"id": seg["id"], "status": "dropped", "from": seg["text"], "to": None, "runs": []})

        return {
            "projectId": self.project_id,
            "fromVersion": from_version,
            "toVersion": to_version,
            "diff": diff_text,
            "segments": rows,
        }

    def restore(
        self,
        *,
        base_version: int,
        target_version: int,
        segment_id: str | None = None,
        actor: str = "user",
    ) -> JsonRecord:
        project = self._load_project()
        doc = project["documents"][SCRIPT_DOC]
        current_version = int(doc["version"])
        if base_version != current_version:
            raise ScriptSheetError(409, "version_conflict", "稿子版本已变化，请重新读取。")

        target = next((h for h in doc.get("history", []) if int(h["version"]) == int(target_version)), None)
        if target is None:
            raise ScriptSheetError(404, "version_not_found", "找不到要退回的版本。")

        if segment_id is None:
            try:
                updated = self.app.store.rollback_document(
                    self.project_id, SCRIPT_DOC, target_version, actor=actor,
                )
            except ProjectStoreError as exc:
                raise _from_store_error(exc) from exc
        else:
            now_segs = split_blocks(doc["blocks"])
            now_idx = next((i for i, s in enumerate(now_segs) if s["id"] == segment_id), -1)
            if now_idx >= 0 and now_segs[now_idx].get("locked"):
                raise ScriptSheetError(409, "block_locked", "这一段已锁住，不能退回。")
            target_segs = split_blocks(target["blocks"])
            target_seg = next((s for s in target_segs if s["id"] == segment_id), None)
            if target_seg is None:
                raise ScriptSheetError(404, "block_not_found", "那一版里没有这一段。")
            if now_idx >= 0:
                now_segs[now_idx] = {**now_segs[now_idx], "text": target_seg["text"]}
            else:
                target_idx = next(i for i, s in enumerate(target_segs) if s["id"] == segment_id)
                now_segs.insert(min(target_idx, len(now_segs)), {**target_seg, "locked": False})
            try:
                updated = self.app.store.save_blocks(
                    self.project_id,
                    SCRIPT_DOC,
                    segments_to_blocks(now_segs),
                    base_version=current_version,
                    actor=actor,
                    reason=f"restore_segment_v{target_version}",
                )
            except ProjectStoreError as exc:
                raise _from_store_error(exc) from exc

        new_doc = updated["documents"][SCRIPT_DOC]
        final_segs = split_blocks(new_doc["blocks"])
        return {
            "version": int(new_doc["version"]),
            "targetVersion": int(target_version),
            "segmentId": segment_id,
            "renamed": {},
            "segments": _public_segments(final_segs),
            "seconds": estimate_seconds([s["text"] for s in final_segs]),
        }

    def add_ref(
        self,
        *,
        base_version: int,
        title: str,
        url: str,
        kind: str = "link",
        platform: str = "未指定",
        note: str = "",
        actor: str = "user",
    ) -> JsonRecord:
        project = self._load_project()
        current_version = int(project["documents"][SCRIPT_DOC]["version"])
        if base_version != current_version:
            raise ScriptSheetError(409, "version_conflict", "稿子版本已变化，请重新读取。")
        if kind not in REF_KINDS:
            raise ScriptSheetError(422, "invalid_parameters", "参考类型不支持。")
        try:
            updated = self.app.store.add_reference(
                self.project_id, title=title, url=url, platform=platform, note=note,
            )
        except ProjectStoreError as exc:
            raise _from_store_error(exc) from exc
        return {"projectId": self.project_id, "refs": _public_refs(updated)}


def open_source(app: StudioApplication, project_id: str):
    """Ask `studio.script_sheet.desk_sheet` first; use `LocalSource` for local-only scripts."""
    desk_sheet = import_module("studio.script_sheet.desk_sheet")
    source = desk_sheet.open_source(app, project_id)
    if source is not None:
        return source
    return LocalSource(app, project_id)


def read_sheet(app: StudioApplication, project_id: str, page: str = "script") -> JsonRecord:
    if page not in PAGES:
        raise ScriptSheetError(400, "invalid_parameters", "页面名称无效。")
    source = open_source(app, project_id)
    sheet = source.read(page=page)
    project = app.store.get_project(project_id)
    for module_name in OPTIONAL_PART_MODULES:
        mod = _load_optional(module_name)
        if mod is None:
            if module_name == "studio.script_sheet.ai":
                ai = sheet.get("ai")
                if not isinstance(ai, dict):
                    sheet["ai"] = _empty_ai()
                else:
                    sheet["ai"] = {**ai, "state": ai.get("state") or "off"}
            continue
        updated = mod.add_part(app, project, page, sheet)
        if isinstance(updated, dict):
            sheet = updated
    return sheet


def save_draft(app: StudioApplication, project_id: str, **kwargs: JsonValue) -> JsonRecord:
    return open_source(app, project_id).save_draft(**kwargs)


def set_lock(app: StudioApplication, project_id: str, **kwargs: JsonValue) -> JsonRecord:
    return open_source(app, project_id).set_lock(**kwargs)


def compare_versions(app: StudioApplication, project_id: str, **kwargs: JsonValue) -> JsonRecord:
    return open_source(app, project_id).compare(**kwargs)


def restore_version(app: StudioApplication, project_id: str, **kwargs: JsonValue) -> JsonRecord:
    return open_source(app, project_id).restore(**kwargs)


def add_ref(app: StudioApplication, project_id: str, **kwargs: JsonValue) -> JsonRecord:
    return open_source(app, project_id).add_ref(**kwargs)

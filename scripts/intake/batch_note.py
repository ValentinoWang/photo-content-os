#!/usr/bin/env python3
"""Write and verify human- and machine-readable batch notes for archived batches."""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord


_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

import json
from pathlib import Path
from typing import Any

from atomic_write import write_json_atomic, write_text_atomic
from media import now_iso, stable_json_hash

BATCH_NOTE_SCHEMA_VERSION = 1
BATCH_NOTE_FILENAME = "batch-note.json"
BATCH_NOTE_MARKDOWN = "batch-note.md"


def _payload_digest(note: JsonRecord) -> str:
    body = {k: v for k, v in note.items() if k != "digest"}
    return stable_json_hash(body)


def build_batch_note(
    *,
    batch_id: str,
    batch_revision: int,
    plan_id: str,
    plan_revision: int,
    renamed: bool,
    place: str,
    event: str = "",
    scene: str,
    note: str,
    mappings: list[JsonRecord],
    skipped: list[JsonRecord],
    missing_copies: list[str],
    authorization: JsonRecord,
    index_revision: int | None = None,
    created_at: str | None = None,
) -> JsonRecord:
    """Assemble an immutable digest-bound note describing one archived batch."""
    if not isinstance(batch_id, str) or not batch_id.strip():
        raise ValueError("batch_id must be a non-empty string")
    if type(batch_revision) is not int or batch_revision < 1:
        raise ValueError("batch_revision must be a positive integer")
    if not isinstance(plan_id, str) or not plan_id.strip():
        raise ValueError("plan_id must be a non-empty string")
    if type(plan_revision) is not int or plan_revision < 0:
        raise ValueError("plan_revision must be a non-negative integer")
    if type(renamed) is not bool:
        raise ValueError("renamed must be a boolean")

    clean_mappings = []
    for entry in mappings:
        clean_mappings.append({
            "asset_id": str(entry["asset_id"]),
            "original": str(entry["original"]),
            "archived": str(entry["archived"]),
            "relative_path": str(entry["relative_path"]),
            "sha256": str(entry["sha256"]),
            "size": int(entry["size"]),
            "tier": entry.get("tier"),
            "renamed": bool(entry.get("renamed", renamed)),
            "source_kind": str(entry.get("source_kind", "media_root")),
            "local_copy_kind": entry.get("local_copy_kind"),
            "thumb_ref": entry.get("thumb_ref"),
            "facts": str(entry.get("facts") or ""),
            "story": str(entry.get("story") or ""),
            "fit": str(entry.get("fit") or ""),
            "tags": list(entry.get("tags") or []),
            "note": str(entry.get("note") or ""),
        })

    payload: JsonRecord = {
        "schema_version": BATCH_NOTE_SCHEMA_VERSION,
        "batch_id": batch_id,
        "batch_revision": batch_revision,
        "plan_id": plan_id,
        "plan_revision": plan_revision,
        "created_at": created_at or now_iso(),
        "renamed": renamed,
        "place": str(place or ""),
        "event": str(event or ""),
        "scene": str(scene or ""),
        "note": str(note or ""),
        "authorization": dict(authorization),
        "version": {
            "schema_version": BATCH_NOTE_SCHEMA_VERSION,
            "batch_revision": batch_revision,
            "plan_revision": plan_revision,
            "index_revision": index_revision,
        },
        "missing_copies": list(missing_copies),
        "mappings": clean_mappings,
        "skipped": list(skipped),
    }
    payload["digest"] = _payload_digest(payload)
    return payload


def _md_cell(value: object) -> str:
    return str(value or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def render_batch_note_markdown(note: JsonRecord) -> str:
    """Render operator-facing Chinese markdown without local absolute paths."""
    mode_label = "按计划改名" if note.get("renamed") else "保留原名（待补名）"
    missing = note.get("missing_copies") or []
    missing_label = "无" if not missing else "、".join(
        "外接盘副本" if item == "external_disk" else str(item) for item in missing
    )
    lines = [
        f"# 归档说明 · 批次 {note.get('batch_id', '')}",
        "",
        f"- 归档时间：{note.get('created_at', '')}",
        f"- 批次版本：r{note.get('batch_revision', 1)}（计划版本 r{note.get('plan_revision', 0)}）",
        f"- 命名方式：{mode_label}",
        f"- 地点：{_md_cell(note.get('place')) or '未填写'}",
        f"- 事件：{_md_cell(note.get('event')) or '未填写'}",
        f"- 场景：{_md_cell(note.get('scene')) or '未填写'}",
        f"- 批注：{_md_cell(note.get('note')) or '无'}",
        f"- 还差一份：{missing_label}",
        f"- 校验摘要：`{str(note.get('digest', ''))[:16]}`",
        "",
        "## 文件映射与说明",
        "",
        "| 原文件名 | 归档文件名 | 分档 | 来源 | 大小 | 指纹 | 说明 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in note.get("mappings") or []:
        source_label = "外来原片（复制）" if item.get("source_kind") == "external" else "照片筛选"
        tier_label = item.get("tier") or "可能有用"
        summary = _md_cell(item.get("note") or item.get("facts") or "")
        lines.append(
            f"| {_md_cell(item.get('original'))} "
            f"| {_md_cell(item.get('archived'))} "
            f"| {_md_cell(tier_label)} "
            f"| {source_label} "
            f"| {int(item.get('size', 0))} B "
            f"| `{str(item.get('sha256', ''))[:12]}` "
            f"| {summary} |"
        )
    skipped = note.get("skipped") or []
    if skipped:
        lines.extend(["", "## 未归档（待决定）", ""])
        for item in skipped:
            lines.append(
                f"- {_md_cell(item.get('original') or item.get('asset_id'))}：{_md_cell(item.get('reason') or '建议删')}"
            )
    lines.append("")
    return "\n".join(lines)


def write_batch_note(target_dir: Path, note: JsonRecord) -> tuple[Path, Path]:
    """Atomically write both JSON and Markdown batch notes into ``target_dir``."""
    directory = Path(target_dir)
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / BATCH_NOTE_FILENAME
    md_path = directory / BATCH_NOTE_MARKDOWN
    write_json_atomic(json_path, note, random_temp=True, fsync=True, cleanup="error", allow_nan=False)
    write_text_atomic(
        md_path,
        render_batch_note_markdown(note),
        random_temp=True,
        fsync=True,
        cleanup="error",
        encoding="utf-8",
    )
    return json_path, md_path


def read_batch_note(note_path: Path) -> JsonRecord:
    """Load and verify a persisted JSON batch note."""
    path = Path(note_path)
    if path.is_symlink():
        raise ValueError("batch note must not be a symlink")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("batch note root must be an object")
    expected = _payload_digest(data)
    if data.get("digest") != expected:
        raise ValueError("batch note digest mismatch")
    return data

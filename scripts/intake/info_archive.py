#!/usr/bin/env python3
"""Local JSON photo info archive indexed by original SHA-256 (U1).

Reuses:
- ``atomic_write.write_json_atomic`` for temp-file + ``os.replace`` atomic persistence
- ``intake.photos_album_pull.acquire_file_lock`` for cross-process mutual exclusion
- ``intake.phone_pack.clean_info`` for sensitive-content redaction (「没有抄录」)

Persists records at ``<media_root>/.desk-state/info-archive.json`` (0700 dir, 0600 file).
Never overwrites corrupt/unreadable files (BE-11) and preserves valid fields on partial
entries (BE-12).
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord, JsonValue


_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
_REPO_ROOT_DIR = str(_Path(__file__).resolve().parents[2])
for _dir in (_REPO_ROOT_DIR, _SCRIPTS_ROOT_DIR):
    if _dir not in _sys.path:
        _sys.path.insert(0, _dir)

import argparse
import errno
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from atomic_write import write_json_atomic
from intake import phone_pack, photos_album_pull, photos_triage
from runtime_paths import local_media_root


INFO_ARCHIVE_SCHEMA_VERSION = 1
INFO_ARCHIVE_FILENAME = "info-archive.json"

_HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_INFO_DICT_FIELDS: tuple[tuple[str, str], ...] = (
    ("text", "文字"),
    ("numbers", "号码"),
    ("address", "地址"),
)
_EXPECTED_ENTRY_FIELDS: tuple[str, ...] = (
    "items",
    "place",
    "event",
    "picture",
    "shotDate",
    "dest",
    "sourceBatch",
    "storedAt",
)
_CONTENT_FIELDS: tuple[str, ...] = ("items", "place", "event", "picture", "shotDate", "dest")


def info_archive_path(
    media_root: str | Path | None = None,
    *,
    store_path: str | Path | None = None,
) -> Path:
    """Return the local JSON path for the photo info archive alongside ``素材归档``."""
    if store_path is not None:
        return Path(store_path).expanduser()
    return local_media_root(media_root) / ".desk-state" / INFO_ARCHIVE_FILENAME


def info_archive_lock_path(
    media_root: str | Path | None = None,
    *,
    store_path: str | Path | None = None,
) -> Path:
    target = info_archive_path(media_root, store_path=store_path)
    return target.parent / f".{target.name}.lock"


def _dest_labels() -> tuple[Mapping[str, str], str | None]:
    try:
        labels = phone_pack._naming_rules()["dest"]
    except FileNotFoundError:
        return {}, "找不到起名规则，没有改动信息库。"
    except (ValueError, KeyError, TypeError):
        return {}, "起名规则格式不对，没有改动信息库。"
    except OSError:
        return {}, "起名规则读不到，没有改动信息库。"

    required = {"photo", "info_del", "info_keep", "temp_del", "ask"}
    if not isinstance(labels, dict) or not required.issubset(labels) or any(
        not isinstance(label, str) or not label.strip() for label in labels.values()
    ):
        return {}, "起名规则格式不对，没有改动信息库。"
    return labels, None


def _extract_raw_lines(record: Mapping[str, JsonValue]) -> list[str]:
    lines: list[str] = []
    raw_items = record.get("items")
    if isinstance(raw_items, (list, tuple)):
        for line in raw_items:
            if isinstance(line, str) and line.strip():
                lines.append(line.strip())
    raw_info = record.get("info")
    if isinstance(raw_info, (list, tuple)):
        for line in raw_info:
            if isinstance(line, str) and line.strip():
                lines.append(line.strip())
    elif isinstance(raw_info, Mapping):
        for key, label in _INFO_DICT_FIELDS:
            values = raw_info.get(key)
            seq = values if isinstance(values, (list, tuple)) else [values]
            for value in seq:
                if isinstance(value, str) and value.strip():
                    lines.append(f"{label}：{value.strip()}")
    return lines


def _clean_text_field(value: JsonValue) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def _normalize_input_record(
    record: Mapping[str, JsonValue],
    *,
    forbidden_ids: Sequence[str] = (),
) -> tuple[JsonRecord | None, str | None]:
    if not isinstance(record, Mapping):
        return None, "invalid_argument"
    raw_sha = record.get("sha256")
    if not isinstance(raw_sha, str):
        return None, "invalid_argument"
    sha = raw_sha.strip().lower()
    if not _HEX64_RE.fullmatch(sha):
        return None, "invalid_argument"

    raw_lines = _extract_raw_lines(record)
    rec_forbidden = list(forbidden_ids)
    extra_forbidden = record.get("forbiddenIds")
    if isinstance(extra_forbidden, (list, tuple)):
        rec_forbidden.extend(str(x) for x in extra_forbidden if isinstance(x, str) and x)

    cleaned_items = phone_pack.clean_info(raw_lines, rec_forbidden)
    return {
        "sha256": sha,
        "items": cleaned_items,
        "place": _clean_text_field(record.get("place")),
        "event": _clean_text_field(record.get("event")),
        "picture": _clean_text_field(record.get("picture")),
        "shotDate": _clean_text_field(record.get("shotDate") or record.get("date")),
        "dest": _clean_text_field(record.get("dest")) or "info_del",
        "sourceBatch": _clean_text_field(record.get("sourceBatch") or record.get("batchId")),
    }, None


def _content_key(entry: Mapping[str, JsonValue]) -> tuple[Any, ...]:
    items = entry.get("items")
    norm_items = tuple(str(x) for x in items) if isinstance(items, list) else ()
    return (
        norm_items,
        _clean_text_field(entry.get("place")),
        _clean_text_field(entry.get("event")),
        _clean_text_field(entry.get("picture")),
        _clean_text_field(entry.get("shotDate")),
        _clean_text_field(entry.get("dest")),
    )


def _read_store_strict(
    path: Path,
    *,
    media_root_hint: Path | None = None,
) -> tuple[JsonRecord | None, str | None]:
    """Read info-archive JSON strictly separating absent vs unreadable (BE-11)."""
    if path.is_symlink():
        return None, "info_archive_unreadable"
    if not path.exists():
        return None, None
    if not path.is_file():
        return None, "info_archive_unreadable"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        if photos_album_pull.is_disk_disconnected_error(exc, media_root_hint):
            return None, "disk_disconnected"
        return None, "info_archive_unreadable"
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "info_archive_unreadable"
    if (
        not isinstance(raw, dict)
        or raw.get("schemaVersion") != INFO_ARCHIVE_SCHEMA_VERSION
        or not isinstance(raw.get("entries"), dict)
    ):
        return None, "info_archive_unreadable"
    return raw, None


def _parse_entry_be12(sha: str, raw: JsonValue) -> tuple[JsonRecord | None, bool]:
    """Parse one entry preserving valid fields and marking uncertain ones (BE-12)."""
    if not isinstance(sha, str) or not _HEX64_RE.fullmatch(sha.strip().lower()):
        return None, False
    if not isinstance(raw, Mapping):
        return None, False
    norm_sha = sha.strip().lower()
    uncertain: list[str] = []

    raw_items = raw.get("items")
    if isinstance(raw_items, list):
        items = [x for x in raw_items if isinstance(x, str)]
        if len(items) != len(raw_items):
            uncertain.append("items")
    else:
        items = []
        uncertain.append("items")

    parsed: dict[str, Any] = {"sha256": norm_sha, "items": items}
    for field in ("place", "event", "picture", "shotDate", "dest", "sourceBatch", "storedAt"):
        val = raw.get(field)
        if isinstance(val, str):
            parsed[field] = val
        else:
            parsed[field] = ""
            uncertain.append(field)

    updated_at = raw.get("updatedAt")
    parsed["updatedAt"] = updated_at if isinstance(updated_at, str) else parsed["storedAt"]

    raw_history = raw.get("history")
    if isinstance(raw_history, list):
        parsed["history"] = [dict(h) for h in raw_history if isinstance(h, Mapping)]
    else:
        parsed["history"] = []

    if uncertain:
        parsed["uncertainFields"] = uncertain
    return parsed, True


def store_info(
    records: Mapping[str, JsonValue] | Sequence[Mapping[str, JsonValue]],
    *,
    media_root: str | Path | None = None,
    store_path: str | Path | None = None,
    forbidden_ids: Sequence[str] = (),
    now_fn: Callable[[], datetime] = photos_triage._now_local,
) -> JsonRecord:
    """Persist photo info entries keyed by original SHA-256 with read-back verification."""
    items_seq: Sequence[Mapping[str, JsonValue]]
    if isinstance(records, Mapping):
        items_seq = [records]
    elif isinstance(records, Sequence) and not isinstance(records, (str, bytes)):
        items_seq = list(records)
    else:
        return {
            "ok": False,
            "code": "invalid_argument",
            "storedCount": 0,
            "updatedCount": 0,
            "unchangedCount": 0,
            "verifiedSha256s": [],
            "message": "信息条目格式不正确。",
        }

    if not items_seq:
        return {
            "ok": True,
            "code": "ok",
            "storedCount": 0,
            "updatedCount": 0,
            "unchangedCount": 0,
            "verifiedSha256s": [],
            "message": "没有需要存入的信息。",
        }

    _, rules_error = _dest_labels()
    if rules_error:
        return {
            "ok": False,
            "code": "naming_rules_unreadable",
            "storedCount": 0,
            "updatedCount": 0,
            "unchangedCount": 0,
            "verifiedSha256s": [],
            "message": rules_error,
        }

    normalized_by_sha: dict[str, JsonRecord] = {}
    ordered_shas: list[str] = []
    for raw_rec in items_seq:
        norm, err = _normalize_input_record(raw_rec, forbidden_ids=forbidden_ids)
        if err is not None or norm is None:
            return {
                "ok": False,
                "code": err or "invalid_argument",
                "storedCount": 0,
                "updatedCount": 0,
                "unchangedCount": 0,
                "verifiedSha256s": [],
                "message": "信息条目缺少有效的原件指纹或格式不对。",
            }
        sha = str(norm["sha256"])
        if sha not in normalized_by_sha:
            ordered_shas.append(sha)
        normalized_by_sha[sha] = norm

    target_path = info_archive_path(media_root, store_path=store_path)
    lock_path = info_archive_lock_path(media_root, store_path=store_path)
    media_root_hint = local_media_root(media_root) if store_path is None else None

    if target_path.parent.is_symlink():
        return {
            "ok": False,
            "code": "info_archive_unreadable",
            "storedCount": 0,
            "updatedCount": 0,
            "unchangedCount": 0,
            "verifiedSha256s": [],
            "message": "信息库目录异常，已停止以免覆盖数据。",
        }
    try:
        photos_triage._ensure_private_dir(target_path.parent)
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            code = "no_space"
            msg = "磁盘空间不够，信息没有写入。"
        elif photos_album_pull.is_disk_disconnected_error(exc, media_root_hint):
            code = "disk_disconnected"
            msg = "素材盘没接上，信息没有写入。"
        else:
            code = "info_archive_unreadable"
            msg = "信息库目录读不到，没有写入。"
        return {
            "ok": False,
            "code": code,
            "storedCount": 0,
            "updatedCount": 0,
            "unchangedCount": 0,
            "verifiedSha256s": [],
            "message": msg,
        }

    with photos_album_pull.acquire_file_lock(lock_path) as acquired:
        if not acquired:
            return {
                "ok": False,
                "code": "busy",
                "storedCount": 0,
                "updatedCount": 0,
                "unchangedCount": 0,
                "verifiedSha256s": [],
                "message": "另一个任务正在写信息库，请稍后再试。",
            }

        existing_doc, read_err = _read_store_strict(target_path, media_root_hint=media_root_hint)
        if read_err is not None:
            msg = (
                "素材盘没接上，信息库读不到，没有改动原文件。"
                if read_err == "disk_disconnected"
                else "信息库文件损坏或读不到，没有改动原文件。"
            )
            return {
                "ok": False,
                "code": read_err,
                "storedCount": 0,
                "updatedCount": 0,
                "unchangedCount": 0,
                "verifiedSha256s": [],
                "message": msg,
            }

        now_iso = now_fn().isoformat()
        if existing_doc is None:
            doc: dict[str, Any] = {
                "schemaVersion": INFO_ARCHIVE_SCHEMA_VERSION,
                "updatedAt": now_iso,
                "entries": {},
            }
            dirty = True
        else:
            doc = dict(existing_doc)
            doc["entries"] = dict(existing_doc["entries"])
            dirty = False

        entries: dict[str, Any] = doc["entries"]
        stored_count = 0
        updated_count = 0
        unchanged_count = 0

        for sha in ordered_shas:
            incoming = normalized_by_sha[sha]
            prev = entries.get(sha)
            if prev is None:
                entries[sha] = {
                    **incoming,
                    "storedAt": now_iso,
                    "updatedAt": now_iso,
                    "history": [],
                }
                stored_count += 1
                dirty = True
                continue
            if not isinstance(prev, Mapping):
                return {
                    "ok": False,
                    "code": "info_archive_unreadable",
                    "storedCount": 0,
                    "updatedCount": 0,
                    "unchangedCount": 0,
                    "verifiedSha256s": [],
                    "message": "信息库里有一条记录损坏，没有改动原文件。",
                }
            if _content_key(prev) == _content_key(incoming):
                unchanged_count += 1
                continue

            old_history = prev.get("history")
            history_list = [dict(h) for h in old_history if isinstance(h, Mapping)] if isinstance(old_history, list) else []
            history_list.append({
                "items": list(prev.get("items") or []) if isinstance(prev.get("items"), list) else [],
                "place": _clean_text_field(prev.get("place")),
                "event": _clean_text_field(prev.get("event")),
                "picture": _clean_text_field(prev.get("picture")),
                "shotDate": _clean_text_field(prev.get("shotDate")),
                "dest": _clean_text_field(prev.get("dest")),
                "sourceBatch": _clean_text_field(prev.get("sourceBatch")),
                "storedAt": _clean_text_field(prev.get("storedAt")),
                "replacedAt": now_iso,
            })
            entries[sha] = {
                **incoming,
                "storedAt": _clean_text_field(prev.get("storedAt")) or now_iso,
                "updatedAt": now_iso,
                "history": history_list,
            }
            updated_count += 1
            dirty = True

        if dirty:
            doc["updatedAt"] = now_iso
            try:
                write_json_atomic(
                    target_path,
                    doc,
                    sort_keys=True,
                    random_temp=True,
                    fsync=True,
                    cleanup="error",
                    mode=0o600,
                    allow_nan=False,
                )
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    code = "no_space"
                    msg = "磁盘空间不够，信息库没有写入。"
                elif photos_album_pull.is_disk_disconnected_error(exc, media_root_hint):
                    code = "disk_disconnected"
                    msg = "素材盘已断开，信息库没有写入。"
                else:
                    code = "info_archive_write_failed"
                    msg = "信息库写入失败，没有覆盖旧数据。"
                return {
                    "ok": False,
                    "code": code,
                    "storedCount": 0,
                    "updatedCount": 0,
                    "unchangedCount": 0,
                    "verifiedSha256s": [],
                    "message": msg,
                }

        # Mandatory read-back verification.
        readback, rb_err = _read_store_strict(target_path, media_root_hint=media_root_hint)
        if rb_err is not None or readback is None:
            return {
                "ok": False,
                "code": rb_err or "readback_mismatch",
                "storedCount": 0,
                "updatedCount": 0,
                "unchangedCount": 0,
                "verifiedSha256s": [],
                "message": "信息写入后读回核对失败。",
            }

        rb_entries = readback["entries"]
        verified: list[str] = []
        for sha in ordered_shas:
            saved = rb_entries.get(sha)
            if not isinstance(saved, Mapping) or _content_key(saved) != _content_key(normalized_by_sha[sha]):
                return {
                    "ok": False,
                    "code": "readback_mismatch",
                    "storedCount": 0,
                    "updatedCount": 0,
                    "unchangedCount": 0,
                    "verifiedSha256s": [],
                    "message": "信息写入后读回核对不一致。",
                }
            verified.append(sha)

        return {
            "ok": True,
            "code": "ok",
            "storedCount": stored_count,
            "updatedCount": updated_count,
            "unchangedCount": unchanged_count,
            "verifiedSha256s": verified,
            "message": f"信息已存好并核对通过（新增 {stored_count} 条，更新 {updated_count} 条，已有 {unchanged_count} 条）。",
        }


def search_info(
    query: str = "",
    *,
    media_root: str | Path | None = None,
    store_path: str | Path | None = None,
) -> JsonRecord:
    """List or keyword-search entries from the local photo info archive."""
    if not isinstance(query, str):
        return {
            "ok": False,
            "code": "invalid_argument",
            "status": "error",
            "query": "",
            "entries": [],
            "skippedInvalidEntries": 0,
            "message": "搜索词必须是文字。",
        }

    return _search_info(query, media_root, store_path, _dest_labels())


def _search_info(
    query: str,
    media_root: str | Path | None,
    store_path: str | Path | None,
    rules: tuple[Mapping[str, str], str | None],
) -> JsonRecord:
    labels, rules_error = rules
    if rules_error:
        return {
            "ok": False,
            "code": "naming_rules_unreadable",
            "status": "unreadable",
            "query": query.strip(),
            "entries": [],
            "skippedInvalidEntries": 0,
            "message": rules_error,
        }

    target_path = info_archive_path(media_root, store_path=store_path)
    media_root_hint = local_media_root(media_root) if store_path is None else None
    doc, read_err = _read_store_strict(target_path, media_root_hint=media_root_hint)
    if read_err is not None:
        msg = (
            "素材盘没接上，信息库读不到。"
            if read_err == "disk_disconnected"
            else "信息库文件损坏或读不到，没有改动原文件。"
        )
        return {
            "ok": False,
            "code": read_err,
            "status": "unreadable",
            "query": query.strip(),
            "entries": [],
            "skippedInvalidEntries": 0,
            "message": msg,
        }
    if doc is None:
        return {
            "ok": True,
            "code": "ok",
            "status": "empty",
            "query": query.strip(),
            "entries": [],
            "skippedInvalidEntries": 0,
            "message": "信息库里还没有记录。",
        }

    needle = query.strip().casefold()
    matched: list[JsonRecord] = []
    skipped_invalid = 0
    for sha_key, raw_entry in doc["entries"].items():
        parsed, ok = _parse_entry_be12(sha_key, raw_entry)
        if not ok or parsed is None:
            skipped_invalid += 1
            continue
        if needle:
            haystack = " ".join([
                parsed["place"],
                parsed["event"],
                parsed["picture"],
                parsed["shotDate"],
                labels.get(parsed["dest"], labels["photo"]),
                *parsed["items"],
            ]).casefold()
            if needle not in haystack:
                continue
        matched.append(parsed)

    matched.sort(
        key=lambda e: (str(e.get("shotDate") or ""), str(e.get("updatedAt") or ""), str(e.get("sha256") or "")),
        reverse=True,
    )
    return {
        "ok": True,
        "code": "ok",
        "status": "ok" if matched else "empty",
        "query": query.strip(),
        "entries": matched,
        "skippedInvalidEntries": skipped_invalid,
        "message": (
            f"共找到 {len(matched)} 条照片信息。"
            if matched
            else (f"没有找到包含「{query.strip()}」的信息。" if query.strip() else "信息库里还没有记录。")
        ),
    }


def _format_cli_entries(
    entries: Sequence[Mapping[str, JsonValue]], labels: Mapping[str, str], *, query: str = ""
) -> str:
    if not entries:
        if query:
            return f"没有找到包含「{query}」的信息。"
        return "信息库里还没有记录。"

    header = f"找到 {len(entries)} 条包含「{query}」的照片信息：" if query else f"共 {len(entries)} 条照片信息："
    lines = [header]
    for idx, entry in enumerate(entries, start=1):
        parts = [
            p
            for p in (
                _clean_text_field(entry.get("shotDate")),
                _clean_text_field(entry.get("place")),
                _clean_text_field(entry.get("event")),
                _clean_text_field(entry.get("picture")),
            )
            if p
        ]
        summary = "｜".join(parts) if parts else "未填日期和场景"
        dest_cn = labels.get(_clean_text_field(entry.get("dest")), labels["photo"])
        lines.append(f"{idx}. {summary}（{dest_cn}）")
        items = entry.get("items")
        if isinstance(items, list) and items:
            for item_line in items:
                if isinstance(item_line, str) and item_line.strip():
                    lines.append(f"   - {item_line.strip()}")
        else:
            lines.append("   - 没有抄录文字条目")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="查看或按词搜索本机照片信息库。")
    parser.add_argument("--media-root", type=Path, default=None, help="本机素材根目录")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="列出信息库里的全部照片信息")
    p_search = sub.add_parser("search", help="按词搜索照片信息")
    p_search.add_argument("keyword", help="要找的词")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    query = args.keyword.strip() if args.command == "search" else ""
    rules = _dest_labels()
    res = _search_info(query, args.media_root, None, rules)
    if not res.get("ok"):
        print(res.get("message") or "信息库读取失败。")
        return 1
    print(_format_cli_entries(res["entries"], rules[0], query=query))
    return 0


__all__ = [
    "INFO_ARCHIVE_FILENAME",
    "INFO_ARCHIVE_SCHEMA_VERSION",
    "info_archive_lock_path",
    "info_archive_path",
    "main",
    "search_info",
    "store_info",
]


if __name__ == "__main__":
    raise SystemExit(main())

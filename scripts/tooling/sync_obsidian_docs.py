#!/usr/bin/env python3
"""Rewrite local path references only in documents declared by the sync contract."""
from __future__ import annotations
import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from typing import TypedDict

    class Change(TypedDict):
        line: int
        before: str
        after: str


    class TargetMeta(TypedDict):
        raw_paths: set[str]
        sources: list[Path]
        grace: int

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)

from atomic_write import atomic_write_text, write_json_atomic
import argparse
import difflib
import json
import re
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from check_obsidian_doc_sync import load_contract, resolve_source_paths, resolve_target_paths
from runtime_paths import repository_root, obsidian_root


def _changed_lines(source: str, rewritten: str) -> list[Change]:
    if source == rewritten:
        return []
    old_lines = source.splitlines()
    new_lines = rewritten.splitlines()
    if len(old_lines) == len(new_lines):
        return [
            {"line": line_no, "before": before, "after": after}
            for line_no, (before, after) in enumerate(zip(old_lines, new_lines), start=1)
            if before != after
        ]
    changes: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=old_lines, b=new_lines).get_opcodes():
        if tag == "equal":
            continue
        changes.append({
            "line": i1 + 1,
            "before": "\n".join(old_lines[i1:i2]),
            "after": "\n".join(new_lines[j1:j2]),
        })
    return changes


def _resolve_only_targets(
    only: Sequence[str],
    target_meta: dict[Path, TargetMeta],
    vault: Path,
) -> list[Path]:
    all_targets = sorted(target_meta.keys())
    resolved_vault = vault.resolve()
    selected: list[Path] = []
    seen: set[Path] = set()
    for raw in only:
        item = str(raw).strip()
        if not item:
            raise ValueError("unknown target in only: <empty>")
        matches: list[Path] = []
        for path in all_targets:
            resolved_path = path.resolve()
            rel_path: str | None = None
            try:
                rel_path = resolved_path.relative_to(resolved_vault).as_posix()
            except ValueError:
                rel_path = None
            if (
                item == str(path)
                or item == str(resolved_path)
                or (rel_path is not None and item == rel_path)
                or item in target_meta[path]["raw_paths"]
            ):
                matches.append(path)
        if not matches:
            matches = [path for path in all_targets if path.name == item]
        if len(matches) != 1:
            raise ValueError(f"unknown target in only: {item}")
        target = matches[0]
        if target not in seen:
            seen.add(target)
            selected.append(target)
    return selected


def sync(
    mapping: dict[str, str],
    *,
    vault: Path,
    evidence: Path | None,
    only: Sequence[str] | None = None,
    dry_run: bool = False,
) -> list[str] | list[JsonRecord]:
    local = repository_root()
    contract = load_contract(local / "doc-sync-contract.json")
    defaults = contract.get("defaults", {})
    default_grace = int(defaults.get("mtime_grace_seconds", 5)) if isinstance(defaults, dict) else 5

    target_meta: dict[Path, dict[str, Any]] = {}
    for pair in contract["pairs"]:
        pair_targets = resolve_target_paths(pair, local, vault)
        pair_sources: list[Path] = []
        if pair.get("source_paths") is not None or pair.get("source_path") is not None:
            pair_sources = resolve_source_paths(pair, local, vault)
        pair_grace = int(pair.get("mtime_grace_seconds", default_grace))
        for target in pair_targets:
            path = Path(target["resolved_path"])
            entry = target_meta.setdefault(
                path,
                {"raw_paths": set(), "sources": [], "grace": pair_grace},
            )
            if isinstance(target.get("path"), str):
                entry["raw_paths"].add(target["path"])
            entry["sources"].extend(pair_sources)
            entry["grace"] = min(entry["grace"], pair_grace)

    selected_targets = (
        sorted(target_meta.keys())
        if only is None
        else _resolve_only_targets(only, target_meta, vault)
    )

    for target in selected_targets:
        sources = target_meta[target]["sources"]
        if not sources or not target.exists():
            continue
        newest_source = max(sources, key=lambda p: p.stat().st_mtime)
        if target.stat().st_mtime > newest_source.stat().st_mtime + target_meta[target]["grace"]:
            raise RuntimeError(
                f"target_stale: {target} is newer than source {newest_source}; refusing to overwrite"
            )

    pattern = (
        re.compile("|".join(re.escape(key) for key in sorted(mapping, key=len, reverse=True)))
        if mapping
        else None
    )

    planned: list[tuple[Path, str, list[dict[str, Any]]]] = []
    for target in selected_targets:
        source = target.read_text(encoding="utf-8")
        rewritten = pattern.sub(lambda match: mapping[match.group()], source) if pattern else source
        planned.append((target, rewritten, _changed_lines(source, rewritten)))

    if dry_run:
        return [
            {"path": str(target), "lines": lines}
            for target, _rewritten, lines in planned
            if lines
        ]

    if evidence is None:
        raise ValueError("evidence path is required when dry_run is False")
    updated: list[str] = []
    evidence.mkdir(parents=True, exist_ok=True)
    for index, (target, rewritten, _lines) in enumerate(planned):
        shutil.copy2(target, evidence / f"document-{index}.md")
        atomic_write_text(target, rewritten, encoding="utf-8")
        updated.append(str(target))
    report = evidence / "updated-documents.json"
    write_json_atomic(report.resolve(), updated, trailing_newline=False, mode=report.stat().st_mode if report.exists() else None, create_parent=False, cleanup="error")
    return updated


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mapping", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, default=None)
    parser.add_argument("--only", action="append", default=None, help="只同步点名的目标文档（可重复传入）")
    parser.add_argument("--dry-run", action="store_true", help="只列出每页会改的行，不写盘")
    args = parser.parse_args()
    if not args.dry_run and args.evidence is None:
        parser.error("--evidence is required unless --dry-run is set")
    try:
        result = sync(
            json.loads(args.mapping.read_text(encoding="utf-8")),
            vault=obsidian_root(),
            evidence=args.evidence,
            only=args.only,
            dry_run=args.dry_run,
        )
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from exc
    if args.dry_run:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    for target in result:
        print(target)

if __name__ == "__main__":
    main()

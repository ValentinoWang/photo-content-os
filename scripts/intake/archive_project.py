#!/usr/bin/env python3
"""Validate and record a project cold-archive candidate without moving media."""

from __future__ import annotations


import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord

_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
from atomic_write import atomic_write_text
import argparse
import errno
import json
import os
import shutil
from pathlib import Path
from typing import Any, Iterable

from media import ANALYSIS_DIR, file_sha256 as sha256_file, now_iso, project_path, safe_slug, write_text_atomic


if __package__ and "." in __package__:
    from ..constants import (
        EXCLUDED_TOP_LEVELS,
        REQUIRED_DIRS,
    )
else:
    import sys as _sys
    from pathlib import Path as _Path
    _sdir = str(_Path(__file__).resolve().parents[1])
    if _sdir not in _sys.path:
        _sys.path.insert(0, _sdir)
    from constants import (
        EXCLUDED_TOP_LEVELS,
        REQUIRED_DIRS,
    )


def readiness(project: Path) -> JsonRecord:
    checks: list[JsonRecord] = []
    final_dir = project / "output" / "final"
    sync_checklist = project / "sync-ready" / "sync-checklist.md"
    additions = project / "additions"
    checks.append({"id": "project_dirs", "passed": all((project / d).is_dir() for d in REQUIRED_DIRS), "evidence": [d for d in sorted(REQUIRED_DIRS) if (project / d).is_dir()]})
    checks.append({"id": "final_output", "passed": final_dir.is_dir() and any(p.is_file() for p in final_dir.iterdir()), "evidence": [p.relative_to(project).as_posix() for p in final_dir.iterdir() if p.is_file()] if final_dir.is_dir() else []})
    checks.append({"id": "sync_checklist", "passed": sync_checklist.is_file() and "[ ]" not in sync_checklist.read_text(encoding="utf-8"), "evidence": [sync_checklist.relative_to(project).as_posix()] if sync_checklist.is_file() else []})
    checks.append({"id": "pending_additions", "passed": additions.is_dir() and not any(p for p in additions.iterdir() if not p.name.startswith(".")), "evidence": [p.relative_to(project).as_posix() for p in additions.iterdir() if not p.name.startswith(".")] if additions.is_dir() else []})
    return {"ready": all(bool(c["passed"]) for c in checks), "checked_at": now_iso(), "checks": checks}


def build_manifest(project: Path, gate: JsonRecord) -> JsonRecord:
    files: list[JsonRecord] = []
    for path in sorted(project.rglob("*")):
        if not path.is_file() or any(part.startswith(".") for part in path.relative_to(project).parts):
            continue
        rel = path.relative_to(project)
        if rel.parts[0] in EXCLUDED_TOP_LEVELS or rel.parts[0] == ANALYSIS_DIR:
            continue
        files.append({"path": rel.as_posix(), "size": path.stat().st_size, "sha256": sha256_file(path)})
    return {"schema_version": 1, "tool": "archive_project", "generated_at": now_iso(), "project": project.name, "readiness": gate, "files": files}


def index_card(project: Path, gate: JsonRecord, manifest: JsonRecord) -> str:
    date = project.name[:8] if project.name[:8].isdigit() else "YYYYMMDD"
    status = "cold_archived" if gate["ready"] else "cooling"
    return f"""# {project.name} 归档索引卡\n\n项目名称：{project.name}\n归档状态：{status}\n生成时间：{manifest['generated_at']}\n归档准入：{'通过' if gate['ready'] else '未通过'}\n\n## 证据\n\n- 归档清单：`archive/{date}_{safe_slug(project.name)}/archive_manifest.json`\n- 项目内文件数：{len(manifest['files'])}\n- 说明：本卡由 `archive_project.py` 生成；云盘、移动硬盘回读和恢复演练仍需独立证据。\n\n## 人工补充\n\n- 检索关键词：\n- iCloud 照片入口：\n- 阿里云盘镜像路径及回读时间：\n- 移动硬盘卷标及路径：\n- 恢复演练证据：\n"""


_DISCONNECT_ERRNOS = frozenset({
    errno.EIO,
    errno.ENXIO,
    errno.ENODEV,
    errno.ESTALE,
    errno.ENOTCONN,
})
_SHA256_HEX_CHARS = frozenset("0123456789abcdef")


def _is_sha256_hex(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in _SHA256_HEX_CHARS for ch in value)


def _is_disconnect_error(exc: OSError) -> bool:
    return exc.errno in _DISCONNECT_ERRNOS


def verify_target(
    manifest_path: Path,
    target: Path,
    *,
    expected_members: Iterable[str] | None = None,
    allow_extra: bool = False,
    ignore_paths: Iterable[str] | None = None,
) -> JsonRecord:
    """Verify a target directory strictly against a manifest.

    Rejects missing/invalid ``files``, empty file sets, missing/extra members,
    symlink/path escapes, size drift, read-back SHA-256 drift, and unreadable
    or disconnected target media.
    """
    failures: list[str] = []
    target_path = Path(target)
    manifest_file = Path(manifest_path)
    ignored = {Path(p).as_posix() for p in (ignore_paths or ())}

    def blocked(error_code: str, *, checked: int = 0, expected_count: int = 0, actual_count: int = 0) -> JsonRecord:
        return {
            "status": "blocked",
            "checked": checked,
            "expected_count": expected_count,
            "actual_count": actual_count,
            "failures": failures,
            "error_code": error_code,
            "target": str(target_path),
        }

    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        failures.append(f"manifest missing: {manifest_file.name}")
        return blocked("manifest_invalid")
    except OSError as exc:
        if _is_disconnect_error(exc):
            failures.append("manifest disk disconnected")
            return blocked("disk_disconnected")
        failures.append(f"manifest unreadable: {exc.strerror or type(exc).__name__}")
        return blocked("manifest_invalid")
    except (ValueError, UnicodeDecodeError):
        failures.append("manifest invalid json")
        return blocked("manifest_invalid")

    if not isinstance(manifest, dict):
        failures.append("manifest root must be an object")
        return blocked("manifest_invalid")
    if "files" not in manifest or not isinstance(manifest["files"], list):
        failures.append("missing files list")
        return blocked("manifest_invalid")
    files = manifest["files"]
    if len(files) == 0:
        failures.append("empty files list")
        return blocked("empty_batch")

    try:
        if not target_path.exists() or not target_path.is_dir():
            failures.append("target directory missing")
            return blocked("disk_disconnected", expected_count=len(files))
        target_root = target_path.resolve(strict=True)
        with os.scandir(target_root) as entries:
            next(entries, None)
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) or _is_disconnect_error(exc):
            failures.append("target disk disconnected")
            return blocked("disk_disconnected", expected_count=len(files))
        failures.append(f"target unreadable: {exc.strerror or type(exc).__name__}")
        return blocked("target_unreadable", expected_count=len(files))

    checked = 0
    seen_paths: set[str] = set()
    error_code: str | None = None

    def mark_error(code: str) -> None:
        nonlocal error_code
        priority = {
            "disk_disconnected": 5,
            "target_unreadable": 4,
            "file_corrupted": 3,
            "member_mismatch": 2,
            "manifest_invalid": 1,
        }
        if error_code is None or priority.get(code, 0) > priority.get(error_code, 0):
            error_code = code

    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item["path"].strip():
            failures.append("invalid manifest file entry")
            mark_error("manifest_invalid")
            continue
        raw_rel = item["path"].strip()
        if "\\" in raw_rel or "\x00" in raw_rel or Path(raw_rel).is_absolute():
            failures.append(f"path escapes target: {raw_rel}")
            mark_error("member_mismatch")
            continue
        relative = Path(raw_rel)
        rel_posix = relative.as_posix()
        if any(part in ("", ".", "..") for part in relative.parts):
            failures.append(f"path escapes target: {raw_rel}")
            mark_error("member_mismatch")
            continue
        if rel_posix in seen_paths:
            failures.append(f"duplicate member: {rel_posix}")
            mark_error("member_mismatch")
            continue
        seen_paths.add(rel_posix)

        size_val = item.get("size")
        expected_sha = item.get("sha256")
        if type(size_val) is not int or size_val < 0 or not _is_sha256_hex(expected_sha):
            failures.append(f"invalid entry metadata: {rel_posix}")
            mark_error("manifest_invalid")
            continue

        joined = target_root / relative
        try:
            if joined.is_symlink():
                checked += 1
                failures.append(f"symlink rejected: {rel_posix}")
                mark_error("member_mismatch")
                continue
            candidate = joined.resolve(strict=False)
            candidate.relative_to(target_root)
        except ValueError:
            failures.append(f"path escapes target: {rel_posix}")
            mark_error("member_mismatch")
            continue
        except OSError as exc:
            if _is_disconnect_error(exc):
                failures.append(f"disk disconnected: {rel_posix}")
                mark_error("disk_disconnected")
                break
            failures.append(f"unreadable: {rel_posix}")
            mark_error("target_unreadable")
            continue

        checked += 1
        try:
            if not candidate.is_file():
                failures.append(f"missing: {rel_posix}")
                mark_error("member_mismatch")
                continue
            actual_size = candidate.stat().st_size
            if actual_size != size_val:
                failures.append(f"size mismatch: {rel_posix}")
                mark_error("file_corrupted")
                continue
            if sha256_file(candidate) != expected_sha:
                failures.append(f"sha256 mismatch: {rel_posix}")
                mark_error("file_corrupted")
                continue
        except OSError as exc:
            if _is_disconnect_error(exc):
                failures.append(f"disk disconnected: {rel_posix}")
                mark_error("disk_disconnected")
                break
            failures.append(f"unreadable: {rel_posix}")
            mark_error("target_unreadable")
            continue

    if expected_members is not None:
        wanted = {Path(m).as_posix() for m in expected_members}
        for missing_member in sorted(wanted - seen_paths):
            failures.append(f"missing expected member: {missing_member}")
            mark_error("member_mismatch")
        for extra_member in sorted(seen_paths - wanted):
            failures.append(f"unexpected manifest member: {extra_member}")
            mark_error("member_mismatch")

    actual_files: set[str] = set()
    if not allow_extra and error_code != "disk_disconnected":
        try:
            for dirpath, _dirnames, filenames in os.walk(target_root):
                base = Path(dirpath)
                for filename in filenames:
                    rel = (base / filename).relative_to(target_root).as_posix()
                    if rel in ignored:
                        continue
                    actual_files.add(rel)
            for extra_rel in sorted(actual_files - seen_paths):
                failures.append(f"unexpected file: {extra_rel}")
                mark_error("member_mismatch")
        except OSError as exc:
            if _is_disconnect_error(exc):
                failures.append("disk disconnected during scan")
                mark_error("disk_disconnected")
            else:
                failures.append(f"target scan unreadable: {exc.strerror or type(exc).__name__}")
                mark_error("target_unreadable")
    else:
        actual_files = {p for p in seen_paths if (target_root / p).is_file()}

    return {
        "status": "passed" if not failures else "blocked",
        "checked": checked,
        "expected_count": len(files),
        "actual_count": len(actual_files),
        "failures": failures,
        "error_code": error_code,
        "target": str(target_path),
    }


def restore_from_manifest(manifest_path: Path, source: Path, destination: Path) -> JsonRecord:
    if destination.exists():
        raise FileExistsError(f"restore destination already exists: {destination}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    destination.mkdir(parents=True)
    copied = 0
    failures: list[str] = []
    for item in manifest.get("files", []):
        relative = Path(str(item["path"]))
        source_file = (source / relative).resolve()
        try:
            source_file.relative_to(source.resolve())
        except ValueError:
            failures.append(f"path escapes source: {relative}")
            continue
        if not source_file.is_file():
            failures.append(f"missing: {relative}")
            continue
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_file, target)
        copied += 1
    verification = verify_target(manifest_path, destination)
    if failures:
        verification["status"] = "blocked"
        verification["failures"] = failures + list(verification["failures"])
    verification["copied"] = copied
    verification["source"] = str(source)
    verification["destination"] = str(destination)
    return verification


def prune_plan(project: Path, manifest_path: Path, index_card_path: Path, receipts: list[Path]) -> JsonRecord:
    blockers: list[str] = []
    gate = readiness(project)
    if not gate["ready"]:
        blockers.append("archive readiness is not passed")
    if not manifest_path.is_file():
        blockers.append("archive manifest is missing")
    if not index_card_path.is_file():
        blockers.append("archive index card is missing")
    for receipt in receipts:
        if not receipt.is_file():
            blockers.append(f"replica receipt is missing: {receipt}")
        elif json.loads(receipt.read_text(encoding="utf-8")).get("status") != "passed":
            blockers.append(f"replica receipt is not passed: {receipt}")
    return {"status": "ready" if not blockers else "blocked", "blockers": blockers, "delete_candidates": [] if blockers else ["project source files require explicit human confirmation"], "safe": False}


def main() -> None:
    parser = argparse.ArgumentParser(description="检查项目归档准入并生成归档清单/索引卡")
    parser.add_argument("project_dir")
    parser.add_argument("--write", action="store_true", help="写入项目内归档清单和索引卡；不移动或删除素材")
    parser.add_argument("--verify-target", type=Path, help="按已有 archive_manifest.json 校验一个目标副本")
    parser.add_argument("--write-receipt", type=Path, help="将目标副本校验结果写入指定回执文件")
    parser.add_argument("--manifest", type=Path, help="归档清单路径；供回读、恢复和瘦身计划使用")
    parser.add_argument("--restore-from", type=Path, help="按归档清单从目标副本恢复到新目录")
    parser.add_argument("--restore-to", type=Path, help="恢复目标目录，必须不存在")
    parser.add_argument("--prune-plan", action="store_true", help="仅生成瘦身阻断计划，不删除文件")
    parser.add_argument("--index-card", type=Path, help="归档索引卡路径")
    parser.add_argument("--receipt", action="append", type=Path, default=[], help="副本回读回执，可重复指定")
    args = parser.parse_args()
    project = project_path(args.project_dir)
    manifest_path = args.manifest or project / "archive" / "completed-projects" / project.name / "archive_manifest.json"
    if args.verify_target:
        result = verify_target(manifest_path, args.verify_target)
        if args.write_receipt:
            args.write_receipt.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(args.write_receipt, json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            result["receipt"] = str(args.write_receipt)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        raise SystemExit(0 if result["status"] == "passed" else 2)
    if args.restore_from:
        if not args.restore_to:
            parser.error("--restore-from requires --restore-to")
        result = restore_from_manifest(manifest_path, args.restore_from, args.restore_to)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        raise SystemExit(0 if result["status"] == "passed" else 2)
    if args.prune_plan:
        index_path = args.index_card or project / "library" / "project-archive-index" / f"{project.name}.archive.md"
        result = prune_plan(project, manifest_path, index_path, args.receipt)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        raise SystemExit(0 if result["status"] == "ready" else 2)
    gate = readiness(project)
    manifest = build_manifest(project, gate)
    result = {"project": str(project), "readiness": gate, "manifest_file_count": len(manifest["files"]), "written": False}
    if args.write:
        archive_dir = project / "archive" / "completed-projects" / project.name
        archive_dir.mkdir(parents=True, exist_ok=True)
        text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        target = (archive_dir / "archive_manifest.json").resolve()
        write_text_atomic(target, text, create_parent=False, fsync=True, cleanup="error",
                          mode=target.stat().st_mode if target.exists() else None)
        index_dir = project / "library" / "project-archive-index"
        index_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(index_dir / f"{project.name}.archive.md", index_card(project, gate, manifest), encoding="utf-8")
        result["written"] = True
        result["archive_manifest"] = str(archive_dir / "archive_manifest.json")
        result["index_card"] = str(index_dir / f"{project.name}.archive.md")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if gate["ready"] else 2)


if __name__ == "__main__":
    main()

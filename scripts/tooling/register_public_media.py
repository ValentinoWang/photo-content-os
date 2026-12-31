#!/usr/bin/env python3
"""Register verified public media files in the repository safety allowlist."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from typing import TypedDict

    class MediaAllowlist(TypedDict):
        schema_version: int
        files: dict[str, JsonRecord]


_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.atomic_write import write_json_atomic
from scripts.constants import MEDIA_ALLOWLIST, MEDIA_SUFFIXES
from scripts.runtime_paths import repository_root


def _error(message: str) -> int:
    print(f"register_public_media: {message}", file=sys.stderr)
    return 2


def _normalize_relative_path(raw: str) -> str:
    if not raw or not raw.strip():
        raise ValueError(f"{raw!r}: 路径不能为空")
    if "\\" in raw:
        raise ValueError(f"{raw}: 请使用正斜杠相对路径")
    if any(char in raw for char in "*?["):
        raise ValueError(f"{raw}: 禁止通配符，必须逐文件登记")
    candidate = Path(raw)
    if candidate.is_absolute() or raw.startswith("~"):
        raise ValueError(f"{raw}: 必须是仓库内相对路径")
    if ".." in candidate.parts:
        raise ValueError(f"{raw}: 路径不能包含 ..")
    normalized = candidate.as_posix()
    if normalized in ("", "."):
        raise ValueError(f"{raw}: 无效的仓库内相对路径")
    if Path(normalized).suffix.lower() not in MEDIA_SUFFIXES:
        raise ValueError(f"{normalized}: 后缀不是媒体文件，不能写进媒体白名单")
    return normalized


def _read_git_index_map(root: Path, targets: set[str]) -> dict[str, str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "--stage", "-z"],
        capture_output=True,
        timeout=60,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"无法读取 Git 索引（{root}）：{detail or f'退出码 {proc.returncode}'}")

    oids: dict[str, str] = {}
    for record in proc.stdout.split(b"\0"):
        if not record:
            continue
        metadata, raw_path = record.split(b"\t", 1)
        rel = raw_path.decode("utf-8")
        if rel not in targets:
            continue
        fields = metadata.decode("ascii").split()
        if len(fields) < 3 or fields[2] != "0":
            raise ValueError(f"{rel}: Git 索引存在未解决冲突，请先解决冲突再登记")
        oids[rel] = fields[1]
    return oids


def _read_git_blobs(root: Path, oids_by_path: dict[str, str]) -> dict[str, bytes]:
    if not oids_by_path:
        return {}
    unique_oids = sorted(set(oids_by_path.values()))
    oid_to_paths: dict[str, list[str]] = {}
    for rel, oid in oids_by_path.items():
        oid_to_paths.setdefault(oid, []).append(rel)

    proc = subprocess.run(
        ["git", "-C", str(root), "cat-file", "--batch"],
        input=("\n".join(unique_oids) + "\n").encode("ascii"),
        capture_output=True,
        timeout=120,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"无法从 Git 索引读取媒体对象：{detail or f'退出码 {proc.returncode}'}")

    batch = proc.stdout
    blobs: dict[str, bytes] = {}
    offset = 0
    for oid in unique_oids:
        end = batch.find(b"\n", offset)
        if end < 0:
            sample = oid_to_paths[oid][0]
            raise ValueError(f"{sample}: Git 索引对象 {oid} 输出不完整，无法读取")
        header = batch[offset:end].split()
        if len(header) != 3 or header[1] != b"blob":
            sample = oid_to_paths[oid][0]
            raise ValueError(f"{sample}: Git 索引对象 {oid} 不可读取")
        size = int(header[2])
        offset = end + 1
        blob = batch[offset:offset + size]
        if len(blob) != size or batch[offset + size:offset + size + 1] != b"\n":
            sample = oid_to_paths[oid][0]
            raise ValueError(f"{sample}: Git 索引对象 {oid} 内容不完整")
        blobs[oid] = blob
        offset += size + 1
    return {rel: blobs[oid] for rel, oid in oids_by_path.items()}


def _read_media_contents(root: Path, paths: list[str]) -> dict[str, bytes]:
    index_oids = _read_git_index_map(root, set(paths))
    contents = _read_git_blobs(root, index_oids)
    for rel in paths:
        if rel in contents:
            continue
        target = root / rel
        try:
            if not target.is_file():
                raise ValueError(f"{rel}: 文件不存在或不是普通文件")
            contents[rel] = target.read_bytes()
        except OSError as exc:
            raise ValueError(f"{rel}: 文件读不到（{exc}）") from exc
    return contents


def _load_allowlist(allowlist_path: Path) -> MediaAllowlist:
    try:
        raw = allowlist_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("files"), dict):
            raise ValueError("格式无效")
        return data
    except (OSError, ValueError, TypeError) as exc:
        raise ValueError(f"{MEDIA_ALLOWLIST}: 白名单文件读不到或格式无效（{exc}）") from exc


def register_public_media(root: Path, reason: str, raw_paths: list[str]) -> int:
    clean_reason = reason.strip()
    if not clean_reason:
        return _error("--reason 不能为空，请写清文件来源及为何不是私人素材")
    if not raw_paths:
        return _error("至少提供一个仓库内相对路径")

    try:
        resolved_root = root.expanduser().resolve()
        normalized_paths = [_normalize_relative_path(raw) for raw in raw_paths]
        contents = _read_media_contents(resolved_root, normalized_paths)
        allowlist_path = resolved_root / MEDIA_ALLOWLIST
        data = _load_allowlist(allowlist_path)
    except ValueError as exc:
        return _error(str(exc))

    files = data["files"]
    for rel in normalized_paths:
        digest = hashlib.sha256(contents[rel]).hexdigest()
        files[rel] = {
            "reason": clean_reason,
            "sha256": digest,
        }

    try:
        write_json_atomic(allowlist_path, data, indent=2, ensure_ascii=False, sort_keys=False)
    except OSError as exc:
        return _error(f"{MEDIA_ALLOWLIST}: 写入失败（{exc}）")

    print(f"已登记 {len(normalized_paths)} 个公开媒体至 {MEDIA_ALLOWLIST}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="逐文件计算 SHA-256 并登记公开媒体到仓库安全白名单"
    )
    parser.add_argument("--reason", required=True, help="一句说明来源与为何不是私人素材的理由")
    parser.add_argument("--root", type=Path, default=None, help="Git 仓库根目录（默认按脚本位置定位）")
    parser.add_argument("paths", nargs="+", help="一个或多个仓库内相对路径")
    args = parser.parse_args(argv)

    try:
        root = args.root if args.root is not None else repository_root(Path(__file__))
    except RuntimeError as exc:
        return _error(f"无法定位仓库根目录：{exc}")
    return register_public_media(root, args.reason, args.paths)


if __name__ == "__main__":
    raise SystemExit(main())

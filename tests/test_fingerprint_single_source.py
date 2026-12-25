"""Single-source-of-truth guard and behavior tests for file SHA-256 hashing (L20)."""
from __future__ import annotations

import ast
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from scripts import media as media_mod
from scripts.atomic_write import write_bytes_atomic
from studio.direct import deliver as direct_deliver
from studio.direct import film as direct_film
from studio.roughcut import cut_plan, export_ticket, film_store, film_submit

SCAN_DIRS = (
    ROOT / "studio",
    ROOT / "scripts" / "pipeline",
    ROOT / "scripts" / "media_ops",
)

# Streaming file SHA-256 helpers explicitly retained outside scripts/media.py.
# Note: scripts/intake/work_copies.py:_sha256_cancellable lies outside SCAN_DIRS
# and is likewise kept because it polls should_stop between chunks to abort mid-read.
ALLOWED_FILE_HASHERS: dict[tuple[str, str], str] = {
    (
        "studio/settings/second_copy.py",
        "_chunked_file_sha256",
    ): "可中途取消的校验（should_stop），file_sha256 不支持取消回调",
    (
        "scripts/media_ops/processing_history.py",
        "_copy_verified_atomic",
    ): "边写边算 sha256 且支持 should_stop 中途取消；并发任务正在修改（L20 避开文件）",
    (
        "scripts/pipeline/select_shots.py",
        "_file_version",
    ): "需同时比对 fstat 前后与 stat（含 st_dev/st_ctime_ns）并返回原始 digest.digest()",
    (
        "studio/roughcut/drafts.py",
        "_sha",
    ): "不在 L20 单元范围内，留待后续单子合并",
    (
        "scripts/pipeline/shot_aesthetics.py",
        "__init__",
    ): "模型权重一次性 file_digest 校验，不在 L20 单元范围内",
    (
        "scripts/media_ops/media_trash_flow.py",
        "_sha256_file",
    ): "不在 L20 单元范围内，留待后续单子合并",
    (
        "scripts/media_ops/media_project_selection.py",
        "digest_file",
    ): "返回带 sha256: 前缀的摘要，不在 L20 单元范围内",
    (
        "scripts/media_ops/migrate_media_layout.py",
        "inventory",
    ): "一次性目录盘点（4MB 分块），不在 L20 单元范围内",
}

ALLOWED_CACHE_DICTS: dict[tuple[str, str], str] = {
    (
        "studio/roughcut/refine_session.py",
        "_digest_cache",
    ): "不在 L20 单元范围内，留待后续单子合并",
}

_CACHE_NAME_TOKENS = ("SHA", "DIGEST", "FINGERPRINT")


def _is_hashlib_sha256_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if not (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "hashlib"
    ):
        return False
    if func.attr == "sha256" and not node.args and not node.keywords:
        return True
    if func.attr == "file_digest":
        return True
    return False


def _uses_binary_file_open(fn: ast.AST) -> bool:
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "open":
            for arg in node.args[:1]:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and "b" in arg.value:
                    return True
            for kw in node.keywords:
                if kw.arg == "mode" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str) and "b" in kw.value.value:
                    return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
            if len(node.args) >= 2:
                arg = node.args[1]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and "b" in arg.value:
                    return True
            for kw in node.keywords:
                if kw.arg == "mode" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str) and "b" in kw.value.value:
                    return True
    return False


def _enclosing_file_hashers(tree: ast.Module) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        has_streaming_sha = any(_is_hashlib_sha256_call(sub) for sub in ast.walk(node))
        if has_streaming_sha and _uses_binary_file_open(node):
            found.append((node.name, node.lineno))
    return found


def _module_cache_dicts(tree: ast.Module) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    for stmt in tree.body:
        target_name: str | None = None
        value: ast.AST | None = None
        ann: ast.AST | None = None
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            target_name = stmt.target.id
            value = stmt.value
            ann = stmt.annotation
        elif isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            target_name = stmt.targets[0].id
            value = stmt.value
        if target_name is None:
            continue
        upper = target_name.upper()
        if "CACHE" not in upper or not any(tok in upper for tok in _CACHE_NAME_TOKENS):
            continue
        is_dict = isinstance(value, ast.Dict) or (
            isinstance(ann, ast.Subscript) and isinstance(ann.value, ast.Name) and ann.value.id == "dict"
        )
        if is_dict:
            found.append((target_name, stmt.lineno))
    return found


def _scan_repo() -> tuple[list[str], list[str], set[tuple[str, str]], set[tuple[str, str]]]:
    hasher_violations: list[str] = []
    cache_violations: list[str] = []
    seen_hashers: set[tuple[str, str]] = set()
    seen_caches: set[tuple[str, str]] = set()

    for base in SCAN_DIRS:
        for py in sorted(base.rglob("*.py")):
            rel = py.relative_to(ROOT).as_posix()
            if rel == "scripts/media.py":
                continue
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=rel)
            for name, lineno in _enclosing_file_hashers(tree):
                key = (rel, name)
                if key in ALLOWED_FILE_HASHERS:
                    assert ALLOWED_FILE_HASHERS[key].strip(), f"empty reason for {key}"
                    seen_hashers.add(key)
                else:
                    hasher_violations.append(f"{rel}:{lineno} {name}")
            for name, lineno in _module_cache_dicts(tree):
                key = (rel, name)
                if key in ALLOWED_CACHE_DICTS:
                    assert ALLOWED_CACHE_DICTS[key].strip(), f"empty reason for {key}"
                    seen_caches.add(key)
                else:
                    cache_violations.append(f"{rel}:{lineno} {name}")

    return hasher_violations, cache_violations, seen_hashers, seen_caches


def test_no_duplicate_file_sha256_or_cache_dicts():
    hasher_violations, cache_violations, seen_hashers, seen_caches = _scan_repo()
    assert not hasher_violations, (
        "Found duplicate streaming file SHA-256 helpers outside scripts/media.py:\n  "
        + "\n  ".join(hasher_violations)
    )
    assert not cache_violations, (
        "Found duplicate SHA-256/digest cache dicts outside scripts/media.py:\n  "
        + "\n  ".join(cache_violations)
    )
    stale_hashers = sorted(set(ALLOWED_FILE_HASHERS) - seen_hashers)
    stale_caches = sorted(set(ALLOWED_CACHE_DICTS) - seen_caches)
    assert not stale_hashers, f"Stale allowlist entries (hashers): {stale_hashers}"
    assert not stale_caches, f"Stale allowlist entries (caches): {stale_caches}"


def test_l20_modules_reuse_media_helpers_and_shot_segments_wrapper():
    assert not hasattr(direct_deliver, "_SHA256_CACHE")
    assert not hasattr(direct_deliver, "_file_sha256")
    assert not hasattr(direct_deliver, "_cached_file_sha256")
    assert not hasattr(direct_film, "_DIGEST_CACHE")
    assert not hasattr(direct_film, "_cached_output_sha256")
    assert not hasattr(cut_plan, "_SHA256_CACHE")
    assert not hasattr(cut_plan, "_cached_file_sha256")
    assert not hasattr(film_store, "_file_sha256")
    assert not hasattr(film_submit, "_file_sha256")
    assert not hasattr(export_ticket, "_sha256_file")

    from pipeline import shot_segments

    assert not hasattr(shot_segments, "_SHA256_CACHE")
    missing = Path("/nonexistent/pdesk-l20-missing-file.mp4")
    fake_st = os.stat(__file__)
    assert shot_segments.cached_sha256(missing, fake_st) is None


def test_200mb_cached_once_and_single_byte_change_invalidates(tmp_path: Path):
    big = tmp_path / "synthetic-200mb.bin"
    block = b"A" * (1024 * 1024)
    with big.open("wb") as handle:
        for _ in range(200):
            handle.write(block)
    assert big.stat().st_size == 200 * 1024 * 1024

    resolved = big.resolve()
    with media_mod._SHA256_CACHE_LOCK:
        for key in list(media_mod._SHA256_CACHE):
            if key[0] == str(resolved):
                media_mod._SHA256_CACHE.pop(key, None)

    calls = 0
    real_sha = media_mod.file_sha256

    def spy_sha(path: Path, **kwargs) -> str:
        nonlocal calls
        if Path(path).resolve() == resolved:
            calls += 1
        return real_sha(path, **kwargs)

    with patch.object(media_mod, "file_sha256", side_effect=spy_sha):
        d1 = media_mod.cached_file_sha256(big)
        d2 = media_mod.cached_file_sha256(big)
        d3 = media_mod.cached_file_sha256(big)
        assert d1 == d2 == d3
        assert calls == 1

        st_before = big.stat()
        with big.open("r+b") as handle:
            handle.seek(100 * 1024 * 1024)
            handle.write(b"B")
        os.utime(big, ns=(st_before.st_atime_ns, st_before.st_mtime_ns + 1_000_000_000))
        assert big.stat().st_size == st_before.st_size

        d4 = media_mod.cached_file_sha256(big)
        assert d4 != d1
        assert calls == 2


def test_readback_verification_catches_corrupted_byte_with_restored_mtime(tmp_path: Path):
    target = tmp_path / "export-20261225-120000-01.mp4"
    original = b"0123456789abcdef" * 1024
    write_bytes_atomic(target, original)

    st_before = target.stat()
    good_sha = media_mod.cached_file_sha256(target)
    assert good_sha == media_mod.file_sha256(target)

    # Corrupt a single byte in place and restore exact mtime_ns/atime_ns (same size & inode).
    with target.open("r+b") as handle:
        handle.seek(17)
        handle.write(b"X")
    os.utime(target, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
    st_after = target.stat()
    assert st_after.st_size == st_before.st_size
    assert st_after.st_mtime_ns == st_before.st_mtime_ns
    assert st_after.st_ino == st_before.st_ino

    # Warm cache still returns the old digest (why readback verification must NOT use cache).
    assert media_mod.cached_file_sha256(target) == good_sha
    # Uncached readback catches the corrupted byte immediately.
    assert media_mod.file_sha256(target) != good_sha

    # Real export_ticket duplicate-response verification path uses uncached file_sha256 and raises 409.
    ticket = {
        "exportId": "ex_0123456789abcdef",
        "state": "registered",
        "versionId": "v1",
        "nextExportId": None,
        "outputPath": str(target),
        "byteSize": st_before.st_size,
        "mtimeNs": st_before.st_mtime_ns,
        "inode": st_before.st_ino,
        "sha256": good_sha,
    }
    with pytest.raises(export_ticket.ExportTicketError) as exc_info:
        export_ticket._duplicate_response(ticket, st_after)
    assert exc_info.value.status == 409
    assert exc_info.value.code == "export_changed"

"""Versioned, atomic persistence for the studio analysis budget."""

from __future__ import annotations

import json
import math
import threading
from pathlib import Path
from typing import Any, Mapping
from scripts.media import write_json_atomic
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from typing import TypedDict
    from scripts.json_types import JsonRecord

    class BudgetState(TypedDict):
        revision: int
        schema_version: str
        budget: dict[str, int | float]


_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[Path, threading.RLock] = {}


def _path_lock(path: Path) -> threading.RLock:
    resolved = path.expanduser().resolve()
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[resolved] = lock
        return lock


if TYPE_CHECKING or __package__:
    from ..constants import (
        ANALYSIS_BUDGET_SCHEMA_VERSION as SCHEMA_VERSION,
        FILE_NAME,
        BUDGET_FIELDS,
        DEFAULT_BUDGET,
    )
else:
    try:
        from studio.constants import (
            ANALYSIS_BUDGET_SCHEMA_VERSION as SCHEMA_VERSION,
            FILE_NAME,
            BUDGET_FIELDS,
            DEFAULT_BUDGET,
        )
    except ImportError:
        from constants import (
            ANALYSIS_BUDGET_SCHEMA_VERSION as SCHEMA_VERSION,
            FILE_NAME,
            BUDGET_FIELDS,
            DEFAULT_BUDGET,
        )


class AnalysisBudgetError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def validate_budget(value: object) -> dict[str, int | float]:
    if not isinstance(value, Mapping) or set(value) != set(BUDGET_FIELDS):
        raise AnalysisBudgetError("analysis_budget_invalid", "分析预算字段不完整或包含未知字段")
    result: dict[str, int | float] = {}
    for field in BUDGET_FIELDS:
        raw = value[field]
        if field == "max_audio_minutes":
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or raw < 0:
                raise AnalysisBudgetError("analysis_budget_invalid", "音频分钟预算必须是非负有限数字")
            result[field] = raw
            continue
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            raise AnalysisBudgetError("analysis_budget_invalid", "图像和素材预算必须是非负整数")
        result[field] = raw
    return result


class AnalysisBudgetStore:
    def __init__(self, settings_dir: Path) -> None:
        self.settings_dir = settings_dir.expanduser().resolve()
        self.path = self.settings_dir / FILE_NAME
        self._lock = _path_lock(self.path)

    def _initial(self) -> BudgetState:
        return {"schema_version": SCHEMA_VERSION, "revision": 1, "budget": dict(DEFAULT_BUDGET)}

    def _validate_state(self, value: object) -> BudgetState:
        if not isinstance(value, dict) or set(value) != {"schema_version", "revision", "budget"}:
            raise AnalysisBudgetError("analysis_budget_state_invalid", "分析预算存储格式无效")
        if value["schema_version"] != SCHEMA_VERSION:
            raise AnalysisBudgetError("analysis_budget_state_invalid", "分析预算存储版本无效")
        revision = value["revision"]
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise AnalysisBudgetError("analysis_budget_state_invalid", "分析预算 revision 无效")
        return {"schema_version": SCHEMA_VERSION, "revision": revision, "budget": validate_budget(value["budget"])}

    def _atomic_write(self, value: BudgetState) -> None:
        self.settings_dir.mkdir(parents=True, exist_ok=True)
        try:
            write_json_atomic(self.path, cast("JsonRecord", value), random_temp=True, temp_prefix=f".{FILE_NAME}.",
                              temp_suffix=".tmp", sort_keys=True, fsync=True, newline="\n",
                              cleanup='error', ignore_cleanup_errors=True, create_parent=False)
        except OSError as exc:
            raise AnalysisBudgetError("analysis_budget_unavailable", "分析预算无法保存") from exc

    def load(self) -> BudgetState:
        with self._lock:
            if not self.path.exists():
                return self._initial()
            if self.path.is_symlink() or not self.path.is_file():
                raise AnalysisBudgetError("analysis_budget_unavailable", "分析预算存储不可用")
            try:
                value = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise AnalysisBudgetError("analysis_budget_state_invalid", "分析预算存储无法读取") from exc
            return self._validate_state(value)

    def update(self, budget: object, *, expected_revision: int) -> BudgetState:
        if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 1:
            raise AnalysisBudgetError("revision_invalid", "expectedRevision 必须是正整数")
        normalized = validate_budget(budget)
        with self._lock:
            current = self.load()
            if current["revision"] != expected_revision:
                raise AnalysisBudgetError("revision_conflict", "分析预算已被更新，请刷新后重试")
            updated: BudgetState = {
                "schema_version": SCHEMA_VERSION,
                "revision": expected_revision + 1,
                "budget": normalized,
            }
            self._atomic_write(updated)
            return updated


__all__ = [
    "AnalysisBudgetError",
    "AnalysisBudgetStore",
    "BUDGET_FIELDS",
    "DEFAULT_BUDGET",
    "SCHEMA_VERSION",
    "validate_budget",
]

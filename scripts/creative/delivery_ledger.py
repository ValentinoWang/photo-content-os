"""Private, append-only journal for one edit. Only export_view is public data.

Each edit replaces one scope (for example a shot's picture or caption). Undo
removes the last change in that scope, even after edits elsewhere. Version IDs
identify decisions, not filenames. Missing media never erases a decision.
"""
from __future__ import annotations

import fcntl
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TextIO

if __package__ == "scripts.creative":
    from ..media import file_sha256, stable_json_hash, utc_now_iso
else:
    from media import file_sha256, stable_json_hash, utc_now_iso


ATTRIBUTIONS = ("已确认人工修改", "AI 建议修改", "AI 推断修改")


@dataclass(frozen=True)
class Operation:
    action: str
    version: str
    recorded_at: str
    previous: str
    attribution: str = ""
    evidence: str = ""
    scope: str = ""
    value: str = ""
    target: str = ""
    artifact: str = ""
    sha256: str = ""

    @property
    def digest(self) -> str:
        return stable_json_hash(asdict(self))


class _State:
    """Replay the same transitions on read and before committing a new row."""

    def __init__(self) -> None:
        self.history: list[Operation] = []
        self.versions: dict[str, Operation] = {}
        self.layers: dict[str, list[Operation]] = {}
        self.missing: set[str] = set()
        self.delivery: Operation | None = None
        self.head = ""

    def apply(self, op: Operation) -> None:
        if not all(isinstance(v, str) for v in asdict(op).values()) or not op.version.strip():
            raise ValueError("invalid ledger fields")
        if op.previous != self.head:
            raise ValueError("broken ledger chain")
        if op.version in self.missing:
            raise ValueError("missing version")
        if op.action in ("edit", "undo"):
            if op.version in self.versions:
                raise ValueError("duplicate version")
            if op.attribution not in ATTRIBUTIONS or not op.evidence.strip():
                raise ValueError("invalid attribution or missing evidence")
            if op.action == "edit":
                if not op.scope.strip() or not op.value.strip():
                    raise ValueError("edit requires a scope and value")
                self.layers.setdefault(op.scope, []).append(op)
            else:
                target = self.versions.get(op.target)
                if target is None or target.action != "edit":
                    raise ValueError("unknown undo target")
                stack = self.layers[target.scope]
                if not stack or stack[-1] != target:
                    raise ValueError("undo target is no longer active")
                stack.pop()
            self.versions[op.version] = op
        elif op.action == "missing":
            # Imported history may have no surviving edit or media at all.
            if not op.evidence.strip():
                raise ValueError("missing evidence")
            self.missing.add(op.version)
        elif op.action == "deliver":
            if op.version not in self.versions or not op.artifact or not op.sha256:
                raise ValueError("unknown delivery version or artifact")
            self.delivery = op
        else:
            raise ValueError("unknown ledger action")
        self.history.append(op)
        self.head = op.digest


def _replay(stream: TextIO) -> _State:
    state = _State()
    for number, line in enumerate(stream, 1):
        try:
            row = json.loads(line)
            digest = row.pop("digest")
            op = Operation(**row)
            state.apply(op)
            if not line.endswith("\n") or digest != state.head:
                raise ValueError("incomplete or altered operation")
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid ledger row {number}") from exc
    return state


class DeliveryLedger:
    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> _State:
        with self.path.open(encoding="utf-8") as stream:
            fcntl.flock(stream, fcntl.LOCK_SH)
            return _replay(stream)

    def _append(self, action: str, version: str, **fields: str) -> Operation:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self.path, "a+", encoding="utf-8", opener=_private_open) as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            stream.seek(0)
            state = _replay(stream)
            op = Operation(action, version, utc_now_iso(), state.head, **fields)
            state.apply(op)
            stream.write(json.dumps({**asdict(op), "digest": state.head}, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            return op

    def append(self, version: str, *, scope: str, value: str, attribution: str, evidence: str) -> Operation:
        return self._append("edit", version, scope=scope, value=value,
                            attribution=attribution, evidence=evidence)

    def undo(self, version: str, *, target: str, attribution: str, evidence: str) -> Operation:
        return self._append("undo", version, target=target, attribution=attribution, evidence=evidence)

    def mark_missing(self, version: str, *, evidence: str) -> Operation:
        return self._append("missing", version, evidence=evidence)

    def deliver(self, version: str, artifact: Path) -> Operation:
        """Bind an explicit delivery to bytes, even if a later edit reuses the path."""
        path = artifact.resolve(strict=True)
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError("delivery requires a nonempty file")
        return self._append("deliver", version, artifact=str(path), sha256=file_sha256(path))

    def history(self) -> tuple[Operation, ...]:
        return tuple(self._read().history)

    def current_edit(self) -> dict[str, str]:
        return {scope: stack[-1].value for scope, stack in self._read().layers.items() if stack}

    def export_view(self) -> dict[str, str] | None:
        """Never fall back to an older delivery or expose paths, notes or edits."""
        state = self._read()
        delivery = state.delivery
        if delivery is None or delivery.version in state.missing:
            return None
        path = Path(delivery.artifact)
        if file_sha256(path) != delivery.sha256:
            raise ValueError("delivery artifact changed")
        return {"filename": path.name, "sha256": delivery.sha256}


def _private_open(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)

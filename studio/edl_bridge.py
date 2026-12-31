"""Read-only bridge for the authoritative workspace EDL file."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.creative.schemas import EDLDocument
    from scripts.json_types import JsonRecord
    from typing import Literal, TypedDict

    class BridgeView(TypedDict):
        schema_version: str
        status: Literal["unavailable", "invalid", "valid", "missing"]
        source: dict[str, str | int | None]
        content: EDLDocument | None
        validation: dict[str, str]


if __package__:
    from .constants import (
        EDL_BRIDGE_SCRIPTS_DIR as SCRIPTS_DIR,
        AUTHORITY_FILE,
        BRIDGE_SCHEMA_VERSION,
        VALIDATOR,
        EDL_SCHEMA_VERSIONS,
        EDL_SCHEMA_PATH,
    )
else:
    try:
        from studio.constants import (
            EDL_BRIDGE_SCRIPTS_DIR as SCRIPTS_DIR,
            AUTHORITY_FILE,
            BRIDGE_SCHEMA_VERSION,
            VALIDATOR,
            EDL_SCHEMA_VERSIONS,
            EDL_SCHEMA_PATH,
        )
    except ImportError:
        from constants import (
            EDL_BRIDGE_SCRIPTS_DIR as SCRIPTS_DIR,
            AUTHORITY_FILE,
            BRIDGE_SCHEMA_VERSION,
            VALIDATOR,
            EDL_SCHEMA_VERSIONS,
            EDL_SCHEMA_PATH,
        )
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from edl_contract import EDLContractError, normalise_edl  # type: ignore  # noqa: E402



def _load_required_fields() -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    try:
        schema = json.loads(EDL_SCHEMA_PATH.read_text(encoding="utf-8"))
        document_fields = schema["required"]
        clip_fields = schema["properties"]["clips"]["items"]["required"]
        script_fields = schema["else"]["required"]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise RuntimeError(f"invalid EDL schema declaration: {EDL_SCHEMA_PATH}") from exc
    if not all(isinstance(fields, list) for fields in (document_fields, clip_fields, script_fields)):
        raise RuntimeError(f"invalid EDL required-field declaration: {EDL_SCHEMA_PATH}")
    if not all(isinstance(field, str) and field for field in document_fields + clip_fields + script_fields):
        raise RuntimeError(f"invalid EDL required-field declaration: {EDL_SCHEMA_PATH}")
    return tuple(document_fields), tuple(clip_fields), tuple(script_fields)


EDL_REQUIRED_FIELDS, EDL_CLIP_REQUIRED_FIELDS, EDL_SCRIPT_REQUIRED_FIELDS = _load_required_fields()


@dataclass(frozen=True)
class EDLBridgeError(ValueError):
    code: str
    message: str
    http_status: int
    state: BridgeView

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


class _DeclaredSchemaError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _source_identity(digest: str | None, size_bytes: int | None = None) -> dict[str, str | int | None]:
    source: dict[str, Any] = {
        "authority_file": AUTHORITY_FILE,
        "content_digest": digest,
    }
    if size_bytes is not None:
        source["size_bytes"] = size_bytes
    return source


def bridge_state(
    status: str,
    *,
    digest: str | None = None,
    size_bytes: int | None = None,
    content: EDLDocument | None = None,
    validation_code: str | None = None,
) -> BridgeView:
    validation: dict[str, Any] = {"status": status, "validator": VALIDATOR}
    if validation_code:
        validation["code"] = validation_code
    return {
        "schema_version": BRIDGE_SCHEMA_VERSION,
        "status": status,
        "source": _source_identity(digest, size_bytes),
        "content": content,
        "validation": validation,
    }


def _raise_identity(message: str = "The authoritative EDL source identity cannot be verified.") -> None:
    raise EDLBridgeError(
        code="edl_source_identity_invalid",
        message=message,
        http_status=409,
        state=bridge_state("unavailable", validation_code="source_identity_invalid"),
    )


def _raise_missing() -> None:
    raise EDLBridgeError(
        code="edl_source_missing",
        message="The authoritative EDL source is missing.",
        http_status=404,
        state=bridge_state("missing", validation_code="source_missing"),
    )


def _raise_invalid_json(digest: str, size_bytes: int) -> None:
    raise EDLBridgeError(
        code="edl_source_invalid",
        message="The authoritative EDL source is not valid JSON.",
        http_status=422,
        state=bridge_state(
            "invalid",
            digest=digest,
            size_bytes=size_bytes,
            validation_code="invalid_json",
        ),
    )


def _raise_contract_invalid(
    digest: str,
    size_bytes: int,
    validation_code: str,
) -> None:
    raise EDLBridgeError(
        code="edl_contract_invalid",
        message="The authoritative EDL source failed the EDL contract.",
        http_status=422,
        state=bridge_state(
            "invalid",
            digest=digest,
            size_bytes=size_bytes,
            validation_code=validation_code,
        ),
    )


def _declared_schema_error(raw: JsonRecord) -> str | None:
    required = EDL_REQUIRED_FIELDS
    if "provenance" not in raw:
        required = EDL_SCRIPT_REQUIRED_FIELDS
    for field in required:
        if field not in raw:
            return f"{field}_missing"
    raw_clips = raw["clips"]
    if isinstance(raw_clips, list):
        for clip in raw_clips:
            if not isinstance(clip, dict):
                continue
            for field in EDL_CLIP_REQUIRED_FIELDS:
                if field not in clip:
                    return f"clip_{field}_missing"
    schema_version = raw.get("schema_version")
    if schema_version not in EDL_SCHEMA_VERSIONS:
        return "schema_version_invalid"
    if raw["doc_type"] != "edit_decision_list":
        return "doc_type_invalid"
    if not isinstance(raw["missing_materials"], list):
        return "missing_materials_invalid"
    return None


def read_edl_bridge(workspace: Path) -> BridgeView:
    """Read one workspace file, hash its exact bytes, and validate its content."""
    try:
        root = Path(workspace).expanduser().resolve()
        source_path = root / AUTHORITY_FILE
        if source_path.is_symlink():
            _raise_identity()
        if not source_path.exists():
            _raise_missing()
        if not source_path.is_file():
            _raise_identity()
        raw_bytes = source_path.read_bytes()
    except EDLBridgeError:
        raise
    except FileNotFoundError:
        _raise_missing()
    except (OSError, RuntimeError, ValueError):
        _raise_identity()

    digest = "sha256:" + hashlib.sha256(raw_bytes).hexdigest()
    size_bytes = len(raw_bytes)
    try:
        raw = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        _raise_invalid_json(digest, size_bytes)

    try:
        if not isinstance(raw, dict):
            raise _DeclaredSchemaError("invalid_json_root")
        declared_error = _declared_schema_error(raw)
        if declared_error:
            raise _DeclaredSchemaError(declared_error)
        content = normalise_edl(raw)
    except _DeclaredSchemaError as exc:
        _raise_contract_invalid(digest, size_bytes, exc.code)
    except EDLContractError as exc:
        _raise_contract_invalid(digest, size_bytes, exc.code)

    return bridge_state(
        "valid",
        digest=digest,
        size_bytes=size_bytes,
        content=content,
        validation_code="valid",
    )

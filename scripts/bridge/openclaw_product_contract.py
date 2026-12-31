#!/usr/bin/env python3
"""Compatibility guard for the current OpenClaw Media local-agent contract."""

from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
_SCRIPTS_ROOT_DIR = str(_Path(__file__).resolve().parents[1])
if _SCRIPTS_ROOT_DIR not in _sys.path:
    _sys.path.insert(0, _SCRIPTS_ROOT_DIR)
import base64
import json
import hashlib
import copy
import re
import sys
from dataclasses import dataclass
from importlib import metadata, util
from pathlib import Path, PurePosixPath
from typing import Any

from runtime_paths import platform_contract_name

if __package__ and "." in __package__:
    from ..constants import (
        SNAPSHOT_PATH,
        SUPPORTED_WHEEL_VERSIONS,
        P1A_OPERATIONS,
        P1A_EXAMPLES,
        VIDEO_IDENTITY_FIELDS,
        VIDEO_STORYBOARD_COLUMNS,
    )
else:
    import sys as _sys
    from pathlib import Path as _Path
    _sdir = str(_Path(__file__).resolve().parents[1])
    if _sdir not in _sys.path:
        _sys.path.insert(0, _sdir)
    from constants import (
        SNAPSHOT_PATH,
        SUPPORTED_WHEEL_VERSIONS,
        P1A_OPERATIONS,
        P1A_EXAMPLES,
        VIDEO_IDENTITY_FIELDS,
        VIDEO_STORYBOARD_COLUMNS,
    )


class ProductContractError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        self.status = {"package_incompatible": 503, "catalog_mismatch": 409}.get(code)
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class Compatibility:
    available: bool
    compatible: bool
    platform: str
    package_version: str | None
    expected_digest: str
    actual_digest: str | None
    upstream_commit: str
    reason: str | None

    def to_dict(self) -> JsonRecord:
        return {
            "schema_version": "photo_content_os_openclaw_compatibility_v1",
            "available": self.available,
            "compatible": self.compatible,
            "platform": self.platform,
            "package_version": self.package_version,
            "expected_digest": self.expected_digest,
            "actual_digest": self.actual_digest,
            "upstream_commit": self.upstream_commit,
            "reason": self.reason,
        }


def load_snapshot() -> JsonRecord:
    data = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ProductContractError("snapshot_invalid")
    validate_snapshot(data)
    return data


def validate_snapshot(data: JsonRecord) -> None:
    """Validate the local upstream pin without pretending it is live HEAD."""

    if data.get("schema_version") != "photo_content_os_openclaw_bridge_v1":
        raise ProductContractError("snapshot_invalid", "unsupported schema_version")
    if data.get("upstream_repository") != "ValentinoWang/openclaw-media":
        raise ProductContractError("snapshot_invalid", "unexpected upstream repository")
    if not re.fullmatch(r"[0-9a-f]{40}", str(data.get("upstream_commit", "")), re.IGNORECASE):
        raise ProductContractError("snapshot_invalid", "upstream_commit must be a git SHA")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", str(data.get("catalog_digest", "")), re.IGNORECASE):
        raise ProductContractError("snapshot_invalid", "catalog_digest must be sha256")
    if data.get("upstream_contract_id") != "openclaw_media_product_v1":
        raise ProductContractError("snapshot_invalid", "unexpected upstream contract id")
    if not isinstance(data.get("upstream_contract_version"), int) or data["upstream_contract_version"] < 1:
        raise ProductContractError("snapshot_invalid", "upstream_contract_version must be positive")
    pipelines = data.get("pipelines")
    if not isinstance(pipelines, dict) or len(pipelines) != 9:
        raise ProductContractError("snapshot_invalid", "snapshot must pin exactly nine pipeline aliases")
    if any(
        not isinstance(alias, str)
        or not alias.strip()
        or not isinstance(pipeline, str)
        or not pipeline.startswith("media.")
        for alias, pipeline in pipelines.items()
    ):
        raise ProductContractError("snapshot_invalid", "pipeline aliases must map to media pipeline ids")
    if "p1a_first_project" in data:
        require_p1a_snapshot(data)
    platforms = data.get("supported_device_platforms")
    if not isinstance(platforms, list) or "macos" not in platforms:
        raise ProductContractError("snapshot_invalid", "macos must be a supported device platform")




def p1a_content_digest(section: JsonRecord, api_schemas: JsonRecord) -> str:
    content = {"contract": section, "api_schemas": api_schemas}
    try:
        raw = json.dumps(
            content, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()
    except (TypeError, ValueError) as exc:
        raise ProductContractError("snapshot_invalid", "invalid P1a JSON content") from exc
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def require_p1a_snapshot(data: JsonRecord) -> JsonRecord:
    """Return the frozen first-project contract section after checking the pin."""
    if "p1a_first_project" not in data:
        raise ProductContractError("p1a_snapshot_missing")
    pin = data["p1a_first_project"]
    if not isinstance(pin, dict) or set(pin) != {"source_sha256", "content_sha256", "contract", "api_schemas"}:
        raise ProductContractError("snapshot_invalid", "invalid P1a pin fields")
    for name in ("source_sha256", "content_sha256"):
        if not isinstance(pin[name], str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", pin[name]):
            raise ProductContractError("snapshot_invalid", f"invalid P1a {name}")
    section, api_schemas = pin["contract"], pin["api_schemas"]
    if not isinstance(section, dict) or not isinstance(api_schemas, dict):
        raise ProductContractError("snapshot_invalid", "invalid P1a contract or api_schemas")
    if pin["content_sha256"] != p1a_content_digest(section, api_schemas):
        raise ProductContractError("snapshot_invalid", "P1a content digest mismatch")

    schema = section.get("schema")
    definitions = schema.get("$defs") if isinstance(schema, dict) else None
    if not isinstance(definitions, dict) or not definitions:
        raise ProductContractError("snapshot_invalid", "missing P1a schema definitions")
    if any(not isinstance(item, dict) for item in (*definitions.values(), *api_schemas.values())):
        raise ProductContractError("snapshot_invalid", "invalid P1a schema definition")

    operations = section.get("operations")
    if not isinstance(operations, list) or len(operations) != len(P1A_OPERATIONS):
        raise ProductContractError("snapshot_invalid", "missing P1a operations")
    for op in operations:
        if (
            not isinstance(op, dict)
            or not all(isinstance(op.get(key), str) and op[key] for key in ("operation_id", "auth", "relative_path"))
            or op.get("method") not in ("GET", "POST")
            or not op["relative_path"].startswith("/")
            or type(op.get("success_status")) is not int
            or not isinstance(op.get("errors"), dict)
            or "request_schema_ref" not in op
            or (op["method"] == "GET" and op["request_schema_ref"] is not None)
            or (op["method"] == "POST" and not isinstance(op["request_schema_ref"], str))
            or not isinstance(op.get("response_schema_ref"), str)
        ):
            raise ProductContractError("snapshot_invalid", "invalid P1a operation fields")
    if {op["operation_id"] for op in operations} != P1A_OPERATIONS:
        raise ProductContractError("snapshot_invalid", "missing or duplicate P1a operation IDs")

    ports = section.get("studio_ports")
    if not isinstance(ports, dict) or set(ports) != {"select_project", "stage_handoff"}:
        raise ProductContractError("snapshot_invalid", "missing P1a Studio ports")
    for port in ports.values():
        if not isinstance(port, dict) or not all(
            isinstance(port.get(key), str) for key in ("request_schema_ref", "response_schema_ref")
        ):
            raise ProductContractError("snapshot_invalid", "invalid P1a Studio port fields")

    examples = section.get("examples")
    if not isinstance(examples, dict) or not all(
        isinstance(examples.get(name), kind) and examples[name] for name, kind in P1A_EXAMPLES.items()
    ):
        raise ProductContractError("snapshot_invalid", "missing or invalid P1a examples")

    def check_refs(value: object) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key != "$ref" and not key.endswith("_schema_ref"):
                    check_refs(child)
                    continue
                if child is None and key != "$ref":
                    continue
                if not isinstance(child, str):
                    raise ProductContractError("snapshot_invalid", "invalid P1a schema reference")
                if child.startswith("#/$defs/"):
                    name, target = child.removeprefix("#/$defs/"), definitions
                elif child.startswith("#/api_schemas/"):
                    name, target = child.removeprefix("#/api_schemas/"), api_schemas
                else:
                    raise ProductContractError("snapshot_invalid", f"invalid P1a schema reference: {child}")
                if name not in target:
                    raise ProductContractError("snapshot_invalid", f"unresolved P1a schema reference: {child}")
        elif isinstance(value, list):
            for child in value:
                check_refs(child)

    check_refs(section)
    check_refs(api_schemas)
    return section


def safe_workspace_ref(value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ProductContractError("invalid_workspace_ref", str(value))
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or path.as_posix() != value or any(part in {"", ".", ".."} for part in path.parts):
        raise ProductContractError("invalid_workspace_ref", value)
    return path.as_posix()




def video_digest(value: JsonRecord) -> str:
    raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def validate_video_handoff(payload: JsonRecord, current_identity: JsonRecord, *, expected_handoff_digest: str) -> JsonRecord:
    """Check a locally delivered descriptor against an explicit, current binding.

    This does not authorize cloud execution or define a second job protocol.
    The binding belongs to the local CreativeProject, never to its title.
    """
    import uuid

    fields = {"identity", "script", "storyboard", "animations", "tts_ref", "handoff_digest"}
    if not isinstance(payload, dict) or set(payload) != fields:
        raise ProductContractError("video_handoff_rejected")
    identity = payload["identity"]
    if not isinstance(identity, dict) or set(identity) != VIDEO_IDENTITY_FIELDS or set(current_identity) != VIDEO_IDENTITY_FIELDS:
        raise ProductContractError("video_identity_rejected")
    for key, value in identity.items():
        if key in {"work_revision", "project_revision"}:
            valid = type(value) is int and value > 0
        elif key == "tenant_id":
            try:
                valid = str(uuid.UUID(value)) == value
            except (ValueError, TypeError, AttributeError):
                valid = False
        elif key == "catalog_digest":
            valid = isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", value) is not None
        else:
            valid = isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) is not None
        if not valid or type(value) is not type(current_identity[key]) or value != current_identity[key]:
            raise ProductContractError("video_identity_rejected")
    if identity["catalog_digest"] != load_snapshot()["catalog_digest"]:
        raise ProductContractError("catalog_digest_mismatch")
    raw = {k: v for k, v in payload.items() if k != "handoff_digest"}
    if video_digest(raw) != payload["handoff_digest"] or payload["handoff_digest"] != expected_handoff_digest:
        raise ProductContractError("handoff_digest_mismatch")
    if not isinstance(payload["script"], str) or not payload["script"].strip():
        raise ProductContractError("video_handoff_rejected")
    rows = payload["storyboard"]
    if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) or set(row) != VIDEO_STORYBOARD_COLUMNS or any(not isinstance(v, str) for v in row.values()) for row in rows):
        raise ProductContractError("video_handoff_rejected")
    shots = [row["shot"] for row in rows]
    if any(not shot for shot in shots) or len(set(shots)) != len(shots):
        raise ProductContractError("video_handoff_rejected")
    animations = payload["animations"]
    if not isinstance(animations, list) or any(not isinstance(row, dict) or set(row) != {"shot", "narration", "requirement"} or any(not isinstance(v, str) for v in row.values()) or row["shot"] not in shots for row in animations):
        raise ProductContractError("video_handoff_rejected")
    if payload["tts_ref"] is not None:
        safe_workspace_ref(payload["tts_ref"])
    # The wire descriptor contains text and controlled refs only, no local paths.
    def check_text(value: object) -> None:
        if isinstance(value, str):
            if re.search(r"(?:^|[\s\"'=(:：])(?:/(?:[\w.-]+/)+[^\s\"']*|[A-Za-z]:[\\/][^\s\"']*)", value) or "\x00" in value:
                raise ProductContractError("video_privacy_rejected")
        elif isinstance(value, dict):
            for child in value.values():
                check_text(child)
        elif isinstance(value, list):
            for child in value:
                check_text(child)
    check_text(payload)
    return copy.deepcopy(payload)


def _wheel_catalog(dist: metadata.Distribution) -> JsonRecord:
    """Check the wheel's RECORD and import location before executing package code."""
    if dist.metadata.get("Name") != "mediapilot" or not dist.read_text("WHEEL"):
        raise ProductContractError("package_incompatible", "wheel_metadata_invalid")
    members = {str(item): item for item in dist.files or () if str(item).startswith("mediapilot/")}
    catalog_name = "mediapilot/data/pipelines.json"
    required = {catalog_name, *(f"mediapilot/{name}.py" for name in (
        "__init__", "cli", "agent", "node_registry", "pipeline_runtime", "remote_client",
        "photo_project_selection", "photo_refine_resume",
    ))}
    if not required.issubset(members):
        raise ProductContractError("package_incompatible", "wheel_files_missing")
    root = Path(dist.locate_file("mediapilot")).resolve()
    spec = util.find_spec("mediapilot")
    if not spec or not spec.origin or Path(spec.origin).resolve() != root / "__init__.py":
        raise ProductContractError("package_incompatible", "wheel_source_mismatch")
    for name, item in members.items():
        if not name.endswith((".py", ".json")):
            continue
        path = Path(item.locate()).resolve()
        if not path.is_relative_to(root) or not item.hash or item.hash.mode != "sha256":
            raise ProductContractError("package_incompatible", "wheel_record_invalid")
        data = path.read_bytes()
        actual = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        if actual != item.hash.value or len(data) != item.size:
            if name == catalog_name:
                raise ProductContractError("catalog_mismatch", "catalog_record_mismatch")
            raise ProductContractError("package_incompatible", "wheel_record_mismatch")
        if name == catalog_name:
            catalog_bytes = data
    try:
        catalog = json.loads(catalog_bytes)
    except ValueError as exc:
        raise ProductContractError("catalog_mismatch", "catalog_invalid") from exc
    if not isinstance(catalog, dict):
        raise ProductContractError("catalog_mismatch", "catalog_invalid")
    return catalog


def _installed_catalog(wheel_metadata: metadata.Distribution | None = None) -> tuple[str | None, JsonRecord | None]:
    try:
        dist = wheel_metadata if wheel_metadata is not None else metadata.distribution("mediapilot")
    except metadata.PackageNotFoundError:
        return None, None
    version = dist.version
    if not version:
        raise ProductContractError("package_incompatible", "wheel_metadata_invalid")
    if version not in SUPPORTED_WHEEL_VERSIONS:
        return version, None
    return version, _wheel_catalog(dist)


def _catalog_error(catalog: JsonRecord, snapshot: JsonRecord) -> str | None:
    expected = snapshot["catalog_digest"]
    if catalog.get("catalog_digest") != expected:
        return "catalog_digest_mismatch"
    if (catalog.get("contract_id") != snapshot["upstream_contract_id"]
            or catalog.get("contract_version") != snapshot["upstream_contract_version"]):
        return "catalog_contract_mismatch"
    try:
        definitions = [dict(item) for item in catalog["pipelines"]]
        if catalog.get("pipeline_count") != len(definitions):
            return "catalog_definitions_mismatch"
        for item in definitions:
            if item.pop("catalog_digest", None) != expected:
                return "catalog_definitions_mismatch"
        definitions.sort(key=lambda item: (item["pipeline_id"], item["version"]))
        raw = json.dumps(definitions, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        if expected != "sha256:" + hashlib.sha256(raw.encode()).hexdigest():
            return "catalog_definitions_mismatch"
    except (KeyError, TypeError, ValueError):
        return "catalog_definitions_mismatch"
    return None


def compatibility(*, require_cloud_platform: bool = False,
                  wheel_metadata: metadata.Distribution | None = None) -> Compatibility:
    snapshot = load_snapshot()
    platform = platform_contract_name()
    version = catalog = reason = None
    try:
        version, catalog = _installed_catalog(wheel_metadata)
    except ProductContractError as exc:
        reason = exc.detail
    except (OSError, ValueError, TypeError, ImportError) as exc:
        reason = f"wheel_unreadable_{type(exc).__name__}"
    if not reason:
        if version is None:
            reason = "mediapilot_not_installed"
        elif version not in SUPPORTED_WHEEL_VERSIONS:
            reason = "wheel_version_unsupported"
        elif catalog is None:
            reason = "wheel_catalog_unavailable"
        else:
            reason = _catalog_error(catalog, snapshot)
    if not reason and require_cloud_platform and platform not in set(snapshot.get("supported_device_platforms") or []):
        reason = "upstream_platform_unsupported"
    return Compatibility(
        available=reason != "mediapilot_not_installed",
        compatible=reason is None,
        platform=platform,
        package_version=version,
        expected_digest=snapshot["catalog_digest"],
        actual_digest=catalog.get("catalog_digest") if catalog else None,
        upstream_commit=str(snapshot["upstream_commit"]),
        reason=reason,
    )


def pipeline_id(alias_or_id: str) -> str:
    snapshot = load_snapshot()
    aliases = snapshot.get("pipelines") or {}
    value = str(alias_or_id).strip()
    resolved = str(aliases.get(value, value))
    if resolved not in set(aliases.values()):
        raise ProductContractError("pipeline_not_allowed", value)
    return resolved


def assert_compatible(*, require_cloud_platform: bool = False,
                      wheel_metadata: metadata.Distribution | None = None) -> Compatibility:
    result = compatibility(require_cloud_platform=require_cloud_platform, wheel_metadata=wheel_metadata)
    if not result.compatible:
        reason = result.reason or "incompatible"
        if reason == "upstream_platform_unsupported":
            raise ProductContractError(reason)
        code = "catalog_mismatch" if reason.startswith("catalog_") else "package_incompatible"
        raise ProductContractError(code, reason)
    return result


def main() -> int:
    result = compatibility(require_cloud_platform="--cloud" in sys.argv)
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0 if result.compatible else 2


if __name__ == "__main__":
    raise SystemExit(main())

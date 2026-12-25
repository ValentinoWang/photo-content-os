"""Validate fake ConcatMCP calls against real Concat tools/list schemas."""
from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
import sys
from typing import Any

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from edit_backends.interface import BackendError

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "concat-tools.json"
DEFAULT_VERSIONS = ("0.2.13", "0.2.14")


@lru_cache(maxsize=1)
def load_concat_specs() -> dict[str, dict[str, dict[str, Any]]]:
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    return {
        version: {tool["name"]: tool for tool in doc.get("tools") or []}
        for version, doc in raw.items()
    }


def _fail(tool: str, detail: str) -> None:
    raise BackendError(f"concat_tool_error:{tool}:{detail}")


def _resolve_ref(ref: str, defs: dict[str, Any]) -> dict[str, Any]:
    if ref.startswith("#/$defs/"):
        name = ref.split("/", 2)[2]
        if name in defs:
            return defs[name]
    raise ValueError(f"unresolved schema ref: {ref}")


def _type_matches(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return type(value) is bool
    if expected == "integer":
        return type(value) is int
    if expected == "number":
        return type(value) in (int, float) and math.isfinite(value)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def _validate(value: Any, schema: dict[str, Any], defs: dict[str, Any], path: str) -> str | None:
    if "$ref" in schema:
        schema = _resolve_ref(schema["$ref"], defs)

    if "const" in schema:
        if value != schema["const"] or (type(value) is bool) != (type(schema["const"]) is bool):
            return f"invalid value at {path}: expected {schema['const']!r}"

    if "enum" in schema:
        if not any(value == opt and (type(value) is bool) == (type(opt) is bool) for opt in schema["enum"]):
            return f"invalid value at {path}: {value!r} not in {schema['enum']!r}"

    if "oneOf" in schema or "anyOf" in schema:
        variants = schema.get("oneOf") or schema.get("anyOf") or []
        # Match tagged object variants by `op` first so errors name the exact missing field.
        if isinstance(value, dict) and isinstance(value.get("op"), str):
            op_val = value["op"]
            tagged = [
                v for v in variants
                if isinstance(v, dict)
                and (v.get("properties", {}).get("op", {}).get("const") == op_val)
            ]
            if tagged:
                return _validate(value, tagged[0], defs, path)
            known_ops = sorted({
                v["properties"]["op"]["const"]
                for v in variants
                if isinstance(v, dict)
                and isinstance(v.get("properties", {}).get("op", {}).get("const"), str)
            })
            if known_ops:
                return f"unknown variant `{op_val}` at {path}"
        errors: list[str] = []
        for variant in variants:
            err = _validate(value, variant, defs, path)
            if err is None:
                return None
            errors.append(err)
        return errors[0] if errors else f"invalid value at {path}"

    expected_type = schema.get("type")
    if isinstance(expected_type, str):
        if not _type_matches(value, expected_type):
            return f"invalid type at {path}: expected {expected_type}"
    elif isinstance(expected_type, list):
        if not any(_type_matches(value, t) for t in expected_type):
            return f"invalid type at {path}: expected one of {expected_type}"

    if isinstance(value, (int, float)) and type(value) is not bool:
        if "minimum" in schema and value < schema["minimum"]:
            return f"value too small at {path}: {value} < {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"value too large at {path}: {value} > {schema['maximum']}"

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            return f"too few items at {path}"
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return f"too many items at {path}"
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                err = _validate(item, item_schema, defs, f"{path}[{idx}]")
                if err is not None:
                    return err

    if isinstance(value, dict):
        props = schema.get("properties")
        required = schema.get("required") or []
        for field in required:
            if field not in value:
                return f"missing field {field}"
        if isinstance(props, dict):
            for key in value:
                if key not in props:
                    if schema.get("additionalProperties") is True:
                        continue
                    return f"unknown field {key}"
            for key, sub_schema in props.items():
                if key in value and isinstance(sub_schema, dict):
                    err = _validate(value[key], sub_schema, defs, f"{path}.{key}")
                    if err is not None:
                        return err

    return None


def check_call(tool: str, args: dict[str, Any] | None = None, *, version: str | None = None) -> None:
    """Validate a Concat MCP tool call against the saved 0.2.13 / 0.2.14 schemas."""
    specs = load_concat_specs()
    versions = (version,) if version is not None else tuple(v for v in DEFAULT_VERSIONS if v in specs)
    if not versions:
        raise RuntimeError(f"no Concat tool specs loaded from {FIXTURE_PATH}")
    payload = {} if args is None else args
    if not isinstance(payload, dict):
        _fail(tool, "invalid arguments: expected object")
    for ver in versions:
        tool_spec = specs[ver].get(tool)
        if tool_spec is None:
            _fail(tool, f"unknown tool {tool}")
        schema = tool_spec.get("inputSchema") or {"type": "object"}
        defs = schema.get("$defs") or {}
        err = _validate(payload, schema, defs, tool)
        if err is not None:
            _fail(tool, f"invalid arguments: {err}")

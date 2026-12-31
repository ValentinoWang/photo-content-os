"""Per-application command definitions shared by HTTP, CLI and OpenAPI."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
import logging
import re
from typing import Any, Callable

from jsonschema import Draft202012Validator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.json_types import JsonRecord
    from studio.server import StudioApplication
    from typing import NotRequired, TypedDict

    class CommandSpec(TypedDict):
        op: str
        legacy: NotRequired[str]
        authorization: str
        cost: bool
        stoppable: bool
        resumable: bool
        parameters: JsonRecord
        responses: dict[str, JsonRecord]
        line: NotRequired[str]
        method: NotRequired[str]
        path: NotRequired[str]


    class CommandCatalog(TypedDict):
        ok: bool
        operations: list[CommandSpec]


    Quotation = Callable[[StudioApplication, JsonRecord], JsonRecord | None]


Result = tuple[int, dict[str, Any]]
Handler = Callable[[Any, str, dict], Result]
RUN_PATH = "/api/desk/run/{op}"
CATALOG_PATH = "/api/desk/catalog"


# Most operations share the same few response shapes. Checking every copy again
# made each start about half a second slower, so equal schemas are checked once.
_checked_schemas: set[str] = set()


def _check_schema(schema: JsonRecord) -> None:
    key = json.dumps(schema, sort_keys=True, ensure_ascii=False)
    if key not in _checked_schemas:
        Draft202012Validator.check_schema(schema)
        _checked_schemas.add(key)


def _failure(status: int, code: str, message: str) -> Result:
    return status, {"ok": False, "error": {"code": code, "message": message}}


@dataclass(frozen=True)
class _Command:
    spec: CommandSpec
    handler: Handler
    parameters: Draft202012Validator
    responses: dict[str, Draft202012Validator]
    quote: Quotation | None = None


class Registry:
    """Register during startup. Handlers receive the context and validated input."""

    def __init__(self):
        self._commands: dict[str, _Command] = {}
        self._legacy: dict[str, str] = {}

    def register(self, line: str, spec: CommandSpec, handler: Handler) -> Result:
        op = spec["op"]
        legacy = spec.get("legacy")
        if op in self._commands or legacy in self._legacy:
            return _failure(409, "duplicate_operation", "这项操作已登记")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", op) or not callable(handler):
            raise ValueError("操作登记无效")
        command = dict(deepcopy(spec), line=line, method="POST", path=RUN_PATH.format(op=op))
        for key in ("authorization", "cost", "stoppable", "resumable"):
            expected = str if key == "authorization" else bool
            if not isinstance(command.get(key), expected):
                raise ValueError("操作说明不完整")
        responses = command["responses"]
        if not responses or any(not re.fullmatch(r"[2-5][0-9]{2}", code) for code in responses):
            raise ValueError("响应说明无效")
        for schema in (command["parameters"], *responses.values()):
            if not isinstance(schema, dict):
                raise ValueError("操作格式无效")
            _check_schema(schema)
        quote_fn = getattr(handler, "quote", None)
        if quote_fn is not None and not callable(quote_fn):
            raise ValueError("报价函数无效")
        self._commands[op] = _Command(
            command, handler, Draft202012Validator(command["parameters"]),
            {code: Draft202012Validator(schema) for code, schema in responses.items()},
            quote=quote_fn,
        )
        if legacy:
            self._legacy[legacy] = op
        return 200, {"ok": True}

    def operation_count(self) -> int:
        return len(self._commands)

    def catalog(self) -> CommandCatalog:
        return {"ok": True, "operations": [deepcopy(c.spec) for c in self._commands.values()]}

    def replacement(self, operation_id: str) -> str | None:
        """Legacy names are canonical OpenAPI operation IDs, never arbitrary paths."""
        return self._legacy.get(operation_id)

    def specification(self, op: str) -> CommandSpec | None:
        command = self._commands.get(op)
        return deepcopy(command.spec) if command else None

    def quote_handler(self, op: str) -> Quotation | None:
        command = self._commands.get(op)
        return command.quote if command else None

    def validate(self, op: str, value: JsonRecord) -> Result | None:
        command = self._commands.get(op)
        if command is None:
            return _failure(404, "route_not_found", "接口不存在")
        if not command.parameters.is_valid(value):
            return _failure(400, "invalid_parameters", "请检查填写的内容")
        return None

    def dispatch(self, ctx, op: str, value: JsonRecord) -> Result:
        failure = self.validate(op, value)
        if failure:
            return failure
        command = self._commands[op]
        status, body = command.handler(ctx, op, value)
        response = command.responses.get(str(status))
        if response is None:
            logging.getLogger(__name__).error("Unregistered response op=%s status=%s", op, status)
        if response is None or not response.is_valid(body):
            return _failure(500, "invalid_response", "操作结果无法读取")
        return status, body

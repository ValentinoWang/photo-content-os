"""Fail closed when the studio OpenAPI and served route inventory drift."""

from __future__ import annotations

import importlib
import json
import re
import sys
import unittest
from pathlib import Path


SYSTEM = Path(__file__).resolve().parents[1]
if str(SYSTEM) not in sys.path:
    sys.path.insert(0, str(SYSTEM))


class DesktopOpenApiRouteSyncTests(unittest.TestCase):
    def test_openapi_methods_equal_the_server_registration(self) -> None:
        contract = importlib.import_module("studio.api_contract")
        server = importlib.import_module("studio.server")
        checked_in = json.loads((SYSTEM / "schemas" / "studio-openapi.json").read_text(encoding="utf-8"))

        documented = {
            (method.upper(), path)
            for path, path_item in checked_in["paths"].items()
            for method in path_item
            if method.lower() in {"get", "post", "patch", "put", "delete"}
        }
        registered = {(item["method"], item["path"]) for item in contract.route_inventory()}

        self.assertEqual(documented, registered)
        self.assertEqual(checked_in, contract.build_openapi())
        self.assertEqual(contract.route_inventory(), server.served_route_inventory())
        for method, path in registered:
            concrete = re.sub(r"\{[^}]+\}", "contract-value", path)
            self.assertTrue(contract.is_registered_route(method, concrete), (method, path))

    def test_desk_and_roughcut_describe_the_actual_transport(self) -> None:
        from studio.api_contract import build_openapi

        paths = build_openapi()["paths"]
        self.assertIn("get", paths["/api/desk/catalog"])
        run = paths["/api/desk/run/{op}"]
        self.assertEqual(run["parameters"][0]["name"], "op")
        self.assertIn("X-Content-OS-CSRF", [p["name"] for p in run["post"]["parameters"]])
        self.assertTrue({"403", "404", "409"} <= run["post"]["responses"].keys())
        self.assertIn("201", paths["/api/review/editing-presets"]["post"]["responses"])
        for path, item in paths.items():
            if "roughcut" in path and "post" in item:
                successes = {code for code in item["post"]["responses"] if code.startswith("2")}
                self.assertEqual(successes, {"200" if path.endswith("/open") else "202"}, path)

    def test_registered_operation_is_identical_in_catalog_and_openapi(self) -> None:
        from studio.api_contract import build_openapi
        from studio.desk.registry import Registry

        desk = Registry()
        spec = {"op": "asks.list", "parameters": {"type": "object", "required": ["limit"],
                "properties": {"limit": {"type": "integer"}}}, "authorization": "browser",
                "cost": False, "stoppable": False, "resumable": False,
                "responses": {"200": {"type": "object", "required": ["ok", "asks"]}}}
        desk.register("base", spec, lambda ctx, op, value: (200, {"ok": True, "asks": []}))
        status, error = desk.register("other", spec, lambda *_: self.fail("overwritten"))
        self.assertEqual((status, error["error"]["code"]), (409, "duplicate_operation"))
        catalog = desk.catalog()
        self.assertEqual(len(catalog["operations"]), 1)
        command = catalog["operations"][0]
        self.assertEqual(command, dict(spec, line="base", method="POST", path="/api/desk/run/asks.list"))
        run = build_openapi(desk)["paths"]["/api/desk/run/{op}"]["post"]
        self.assertEqual(run["x-operations"], [command])
        self.assertEqual(run["requestBody"]["content"]["application/json"]["schema"], spec["parameters"])
        self.assertEqual(run["responses"]["200"]["content"]["application/json"]["schema"], spec["responses"]["200"])
        self.assertEqual(desk.dispatch(None, "asks.list", {"limit": 3}), (200, {"ok": True, "asks": []}))
        self.assertEqual(desk.dispatch(None, "asks.list", {"limit": "3"})[0], 400)
        self.assertEqual(desk.dispatch(None, "unregistered", {})[0], 404)

    def test_equal_schemas_are_checked_once_and_bad_ones_every_time(self) -> None:
        from unittest.mock import patch

        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import SchemaError
        from studio.desk import registry as desk_registry

        shape = {"type": "object", "required": ["ok"], "title": "只在这条测试里出现的样子"}

        def spec(op: str, parameters: dict) -> dict:
            return {"op": op, "parameters": parameters, "authorization": "browser", "cost": False,
                    "stoppable": False, "resumable": False, "responses": {"200": dict(shape), "404": dict(shape)}}

        desk = desk_registry.Registry()
        with patch.object(Draft202012Validator, "check_schema", wraps=Draft202012Validator.check_schema) as check:
            for number in range(20):
                desk.register("base", spec(f"start.op{number}", dict(shape)), lambda *_: (200, {"ok": True}))
        self.assertEqual(desk.operation_count(), 20)
        self.assertEqual(check.call_count, 1)

        bad = {"type": "no-such-type", "title": "写错的格式"}
        for attempt in range(2):
            with self.assertRaises(SchemaError, msg=f"第 {attempt + 1} 次"):
                desk.register("base", spec("start.bad", bad), lambda *_: (200, {"ok": True}))
        self.assertEqual(desk.operation_count(), 20)


if __name__ == "__main__":
    unittest.main()

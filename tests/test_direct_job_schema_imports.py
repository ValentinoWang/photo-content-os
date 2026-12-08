"""Test-Atom: U01 preserves direct contracts across isolated import paths."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("first,api_name,cwd", [
    ("studio.direct.style_contract", "studio.api_contract", ROOT),
    ("studio.api_contract", "studio.api_contract", ROOT),
    ("studio.direct.style_contract", "api_contract", ROOT / "studio"),
])
def test_direct_contract_import_orders_match_checked_in_openapi(first, api_name, cwd):
    code = """
import importlib, json, sys
if sys.argv[3] not in sys.path:
    sys.path.insert(0, sys.argv[3])
importlib.import_module(sys.argv[1])
api = importlib.import_module(sys.argv[2])
from studio.direct.job_schema import _direct_job_schema
assert api._direct_job_schema is _direct_job_schema
print(json.dumps({'openapi': api.build_openapi(), 'inventory': api.route_inventory()}))
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    result = subprocess.run([sys.executable, "-c", code, first, api_name, str(ROOT / "scripts")], cwd=cwd,
                            env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    actual = data["openapi"]
    expected = json.loads((ROOT / "schemas/studio-openapi.json").read_text(encoding="utf-8"))
    for name in ("DirectJob", "DirectStyleDraft"):
        assert actual["components"]["schemas"][name] == expected["components"]["schemas"][name]
    assert actual["paths"]["/api/direct/styles"]["get"] == expected["paths"]["/api/direct/styles"]["get"]
    documented = {(method.upper(), path, operation["operationId"])
                  for path, methods in expected["paths"].items()
                  for method, operation in methods.items()
                  if method.lower() in {"get", "post", "patch", "put", "delete"}}
    assert {(route["method"], route["path"], route["operation_id"])
            for route in data["inventory"]} == documented


def test_openapi_export_cli_with_original_pythonpath(tmp_path):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    output = tmp_path / "openapi.json"
    subprocess.run([sys.executable, str(ROOT / "scripts/tooling/export_studio_openapi.py"),
                    "--output", str(output)], cwd=ROOT / "studio", env=env,
                   text=True, capture_output=True, check=True)
    assert json.loads(output.read_text(encoding="utf-8")) == json.loads(
        (ROOT / "schemas/studio-openapi.json").read_text(encoding="utf-8"))

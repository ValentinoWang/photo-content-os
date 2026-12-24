"""Regression coverage for supported script entry points."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_outline_contract_direct_script(tmp_path):
    # Only the external vault is synthetic. Check the real scripts and local docs.
    contract = json.loads((ROOT / "doc-sync-contract.json").read_text(encoding="utf-8"))
    for pair in contract["pairs"]:
        for target in pair["target_paths"]:
            relative = Path(target["path"]).relative_to("$OBSIDIAN_ROOT")
            page = tmp_path / relative
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_text("\n".join(pair["common_markers"] + target["markers"]), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "scripts/check_outline_contract.py", "."],
        cwd=ROOT, env={**os.environ, "OBSIDIAN_ROOT": str(tmp_path)},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "闭环契约检查通过" in result.stdout
    assert "协议文档同步检查通过" in result.stdout


@pytest.mark.parametrize(
    ("search_path", "module"),
    [(ROOT, "scripts.direct_video.recipe_library"),
     (ROOT / "scripts", "direct_video.recipe_library")],
)
def test_recipe_library_import_modes(search_path, module, tmp_path):
    code = "import sys; sys.path.insert(0, sys.argv[1]); __import__(sys.argv[2])"
    result = subprocess.run(
        [sys.executable, "-I", "-c", code, str(search_path), module],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_recipe_library_direct_script(tmp_path):
    result = subprocess.run(
        [sys.executable, "-I", str(ROOT / "scripts/direct_video/recipe_library.py"), "--help"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr

"""Regression coverage for the supported recipe-library entry points."""

import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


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

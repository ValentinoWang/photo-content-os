"""Creative state, image read and compatibility regressions."""
import builtins
import json
import sys
from pathlib import Path
from typing import get_args, get_type_hints

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from bridge.schemas import PairingResult
from creative import generate_ai_edit_log, generate_ai_prompt, generate_storyboard_edl, schemas
from llm import parse_markdown_frontmatter_or_empty


@pytest.mark.parametrize("shape,field,values,nullable,optional", [
    (PairingResult, "pairing_status", {"paired", "rejected", "unavailable"}, False, False),
    (schemas.ManifestItem, "live_photo_status", {"complete_heic_mov_xmp", "heic_mov_missing_xmp"}, True, True),
    (schemas.VersionReview, "task_status", {"success"}, False, True),
    (schemas.VersionReview, "technical_status", {"pass", "warning", "fail"}, False, True),
    (schemas.CompactVersionContext, "technical_status", {"pass", "warning", "fail", "unknown"}, True, False),
    (schemas.OutputReviewResult, "task_status", {"success", "partial", "blocked"}, False, True),
    (schemas.OutputReviewResult, "technical_status", {"pass", "warning", "fail", "unknown"}, False, True),
])
def test_state_wire_values_and_optionality(shape, field, values, nullable, optional):
    annotation = get_type_hints(shape)[field]
    args = get_args(annotation)
    if nullable:
        assert type(None) in args
        annotation = next(arg for arg in args if arg is not type(None))
    assert set(get_args(annotation)) == values
    assert (field in shape.__optional_keys__) is optional
    for value in values:
        assert json.loads(json.dumps({field: value}))[field] == value


def test_frontmatter_public_aliases_accept_text_keyword():
    for module in (generate_ai_edit_log, generate_storyboard_edl):
        assert module.parse_frontmatter is parse_markdown_frontmatter_or_empty
        assert module.parse_frontmatter(text="---\nname: value\n---\n") == {"name": "value"}


def test_hash_missing_corrupt_and_valid_image(tmp_path):
    image = pytest.importorskip("PIL.Image")
    assert generate_ai_prompt.average_hash(tmp_path / "missing.png") is None
    valid = tmp_path / "valid.png"
    image.new("RGB", (8, 8), "white").save(valid)
    assert generate_ai_prompt.average_hash(valid) == (1 << 64) - 1
    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"not an image")
    with pytest.raises(OSError):
        generate_ai_prompt.keyframe_hashes(tmp_path, {"keyframes": ["corrupt.png"]})


def test_hash_permission_error_is_not_missing(tmp_path, monkeypatch):
    image = pytest.importorskip("PIL.Image")
    def denied(*args, **kwargs):
        raise PermissionError("denied image")
    monkeypatch.setattr(image, "open", denied)
    with pytest.raises(PermissionError, match="denied image"):
        generate_ai_prompt.keyframe_hashes(tmp_path, {"keyframes": ["frame.png"]})


def test_hash_import_error_is_not_missing(tmp_path, monkeypatch):
    original_import = builtins.__import__
    def fail_pillow(name, *args, **kwargs):
        if name == "PIL":
            raise ImportError("Pillow unavailable")
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", fail_pillow)
    with pytest.raises(ImportError, match="Pillow unavailable"):
        generate_ai_prompt.average_hash(tmp_path / "frame.png")

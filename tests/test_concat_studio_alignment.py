"""Verify Concat primary-editor wiring across Studio diagnostics, roughcut capabilities and UI."""
from pathlib import Path

from scripts.creative.roughcut_capabilities import capabilities_for_choice


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "studio/static"


def test_roughcut_capabilities_accepts_concat_honestly():
    ready = capabilities_for_choice({"editor": "concat", "method": "external"}, ready=True)
    assert ready["editor"] == "concat"
    assert ready["can_generate"] is False
    assert ready["block_reason"] == "multi_source_unverified"

    absent = capabilities_for_choice({"editor": "concat", "method": "external"}, ready=False)
    assert absent["can_generate"] is False
    assert absent["block_reason"] == "editor_not_ready"


def test_studio_views_expose_concat_as_primary_open_source_editor():
    view_js = (STATIC / "review-view.js").read_text(encoding="utf-8")
    cut_js = (STATIC / "review-cut.js").read_text(encoding="utf-8")
    common_js = (STATIC / "review-common.js").read_text(encoding="utf-8")
    server_py = (ROOT / "studio/server.py").read_text(encoding="utf-8")

    assert "Concat（开源主力）" in view_js
    assert "Concat（开源主力）" in cut_js
    assert "concat:'用 Concat'" in common_js
    assert "concat_app_unavailable" in common_js
    assert "get_backend('concat')" in server_py

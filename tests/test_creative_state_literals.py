"""State annotations cover the strings emitted and consumed by creative workflows."""
import json
from pathlib import Path
import sys
from typing import get_args, get_type_hints

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from creative import audio_plan, roughcut_capabilities, schemas, spoken_edit


# Test-Atom: every closed state retains all historical wire spellings and optionality.
@pytest.mark.parametrize("shape,field,values", [
    (schemas.CapabilityCell, "mode", {"auto", "manual"}),
    (schemas.GainFactor, "kind", {"base_and_fade", "duck", "loop_cut_in", "loop_cut_out"}),
    (schemas.AudioSegment, "kind", {"clip", "bed", "music"}),
    (schemas.PreviewRenderPlan, "mode", {"mixed_roughcut"}),
    (schemas.AlignmentSentenceRow, "status", {"matched", "missing"}),
    (schemas.ScriptAlignmentReceipt, "mode", {"transcript_only", "script"}),
    (schemas.EditSuggestionsPayload, "status", {"candidate"}),
    (schemas.CheckEntry, "status", {"passed", "failed", "unknown"}),
    (schemas.OutputCheckReport, "status", {"passed", "failed", "unknown"}),
    (schemas.ScoreDimensionDetail, "status", {"needs_visual_semantic_review", "automated_vlm_review", "automated"}),
    (schemas.CreativeReview, "status", {"complete", "partial"}),
    (schemas.VlmSemanticReview, "status", {"unavailable", "failed", "success"}),
])
def test_wire_literals(shape, field, values):
    assert set(get_args(get_type_hints(shape)[field])) == values
    for value in values:
        assert json.loads(json.dumps({field: value}))[field] == value
    if shape in (schemas.AudioSegment, schemas.AlignmentSentenceRow, schemas.ScriptAlignmentReceipt,
                 schemas.OutputCheckReport, schemas.ScoreDimensionDetail, schemas.CreativeReview,
                 schemas.VlmSemanticReview):
        assert field in shape.__optional_keys__


# Test-Atom: capability matrix emits both modes; audio values survive a plan consumer.
def test_capability_and_audio_production():
    modes = set()
    for editor in ("concat", "otio_kdenlive", "chatcut", "openchatcut", "openfilm"):
        for method in ("external", "guide", "self"):
            result = roughcut_capabilities.capabilities_for_choice({"editor": editor, "method": method}, ready=True)
            modes.update(cell["mode"] for cell in [*result["techniques"].values(), result["swap"]])
    assert modes == {"auto", "manual"}
    for kind in ("clip", "bed", "music"):
        segment = audio_plan._segment(identity=kind, kind=kind, source="x", start=0, end=4,
            source_start=0, volume=1, fade_in=0, fade_out=0,
            ducks=[{"start_sec": 1, "end_sec": 2, "ramp_sec": .1, "gain": .5}])
        segment = json.loads(json.dumps(segment))
        assert segment["kind"] == kind
        assert {factor["kind"] for factor in segment["gain_envelope"]["factors"]} == {"base_and_fade", "duck"}
        assert audio_plan.gain_at(segment, 1.5) == .5


# Test-Atom: script alignment emits both modes and both sentence outcomes without changing JSON.
@pytest.mark.parametrize("handoff,expected_mode,expected_rows", [
    (None, "transcript_only", []),
    ({"identity": {"work_id": "w", "work_revision": 1}, "script": "你好。再见。"}, "script", ["matched", "missing"]),
])
def test_alignment_paths(handoff, expected_mode, expected_rows):
    document = {"segments": [{"precision": "word", "speaker": None, "words": [
        {"text": "你好。", "start": 0, "end": 1}]}], "auto_cut_allowed": True}
    receipt, _, _ = spoken_edit.script_alignment(document, handoff, threshold=.4, min_chars=1)
    receipt = json.loads(json.dumps(receipt, ensure_ascii=False))
    assert receipt["mode"] == expected_mode
    assert [row["status"] for row in receipt["sentences"]] == expected_rows

"""Test-Atom: U08 trash verification distinguishes read errors in diagnostics."""

import logging
from unittest.mock import patch

import pytest

import test_media_trash_flow as trash_fixtures


@pytest.fixture
def setup_flow():
    case = trash_fixtures.MediaTrashFlowTests()
    case.setUp()
    try:
        _, item = case.write_media("one.jpg", b"original")
        yield case, item
    finally:
        case.tearDown()


@pytest.mark.parametrize("outcome", [False, FileNotFoundError("missing"), OSError("unreadable")])
def test_move_verification_failure_preserves_location_and_diagnoses_exceptions(setup_flow, caplog, outcome):
    case, item = setup_flow
    flow = case.flow()
    with patch.object(case.backend, "verify_in_trash", side_effect=outcome if isinstance(outcome, Exception) else None,
                      return_value=outcome), caplog.at_level(logging.ERROR):
        result = flow.trash_confirmed_candidates(case.confirmation_for(item), operator="operator", second_confirmation=True)
    pending = result["pending"][0]
    assert result["status"] == "partial" and result["receipts"] == []
    assert pending["failure_code"] == "post_move_verification_failed"
    assert pending["trash_location_id"] in case.backend.locations
    assert case.backend.locations[pending["trash_location_id"]].read_bytes() == b"original"
    assert ("Trash backend verification raised" in caplog.text) == isinstance(outcome, Exception)


@pytest.mark.parametrize("stage,outcome", [
    ("backend", False), ("backend", FileNotFoundError("missing")),
    ("backend", OSError("unreadable")), ("hash", OSError("unreadable")),
    ("hash", "0" * 64), ("success", None),
])
def test_restore_verification_preserves_content_and_diagnostics(setup_flow, caplog, stage, outcome):
    case, item = setup_flow
    flow = case.flow()
    receipt = flow.trash_confirmed_candidates(case.confirmation_for(item), operator="operator", second_confirmation=True)["receipts"][0]
    if stage == "backend":
        target, name = case.backend, "verify_restored"
    else:
        target, name = flow, "content_hasher"
    original = getattr(target, name)
    with patch.object(target, name, side_effect=outcome if isinstance(outcome, Exception) else None,
                      return_value=original if stage == "success" else outcome) as mocked, caplog.at_level(logging.ERROR):
        if stage == "success":
            mocked.side_effect = original
        restored = flow.restore_receipt(receipt)
    assert (case.root / "one.jpg").read_bytes() == b"original"
    assert restored["trash_location_id"] == receipt["trash_location_id"]
    if stage == "success":
        assert restored["status"] == "restored"
    else:
        assert restored["status"] == "pending"
        assert restored["restore_result"]["failure_code"] == ("restore_verification_failed" if stage == "backend" else "restore_hash_mismatch")
    assert ("raised" in caplog.text or "hash read failed" in caplog.text) == isinstance(outcome, Exception)

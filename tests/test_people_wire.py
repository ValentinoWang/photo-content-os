import hashlib
import json
from pathlib import Path

import pytest

from scripts.intake import phone_port, phone_sync


def test_contract_mirror():
    root = Path(__file__).resolve().parents[1]
    spec = root / "scripts/intake/desk_people_rules.json"
    lock = root / "tests/fixtures/desk-people.source.sha256"
    assert hashlib.sha256(spec.read_bytes()).hexdigest() == lock.read_text().split()[0]
    assert hashlib.sha256(spec.with_name("people_wire.py").read_bytes()).hexdigest() == json.loads(spec.read_bytes())["validatorSha256"]


def test_answer_digest_and_privacy():
    row = dict(itemId="1"*32, tier="good", reviewed="viewed", reason=None, toEdit=False)
    old = json.dumps([row], sort_keys=True, separators=(",", ":")).encode()
    digest = phone_sync._compute_decision_digest([row])
    assert digest == hashlib.sha256(old).hexdigest()
    row["people"] = [dict(op="self", face="a"*32, answer="看不清")]
    assert digest != phone_sync._compute_decision_digest([row])
    batch = dict(batchId="2"*32, decisionId="3"*32, revision=1, items=[row])
    assert phone_port.validate_decisions_payload({"batches": [batch]}) == [batch]
    row["people"][0]["latitude"] = 1
    with pytest.raises(phone_port.DeskUnreadable):
        phone_port.validate_decisions_payload({"batches": [batch]})


@pytest.mark.parametrize("bad", ["a/b", "ZPERSONFORFACE", "12345", "PHAsset", "A"*32, "1.5,2.5", "localIdentifier"])
def test_private_values(bad):
    from scripts.intake.people_wire import answers
    with pytest.raises(ValueError):
        answers([dict(op="name", face="b"*32, name=bad)])


def test_since_and_batch_person_scope():
    from scripts.intake import people_wire
    face = dict(id="a"*32, box=[0, 0, .2, .2], person="b"*32, days=1, since="2001-02")
    source = dict(presence="不知道", faces=[face])
    assert people_wire.photo(source, "photo", "fine") == source
    for bad in ("2001", "2001-02-01", "2001-13", None):
        with pytest.raises(ValueError):
            people_wire.photo(dict(source, faces=[dict(face, since=bad)]), "photo", "fine")
    edits = [dict(op="assign", face=face["id"], person="c"*32)]
    assert people_wire.answers(edits, source, {"c"*32}) == edits
    for persons in (None, {"b"*32}):
        with pytest.raises(ValueError):
            people_wire.answers(edits, source, persons)
    with pytest.raises(ValueError):
        people_wire.answers([dict(edits[0], face="d"*32)], source, {"c"*32})

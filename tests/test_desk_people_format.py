import json
from pathlib import Path

import pytest

from studio.desk.people.format import display, validate


def sample():
    file = Path(__file__).parents[1] / "studio/desk/people/example.jsonl"
    return [json.loads(line) for line in file.read_text().splitlines()]


def test_four_photos():
    rows = sample()
    assert validate(rows) == 0
    for day, topic, kind in [
        ("2025-05-20", "课堂作业", "classmate"), ("2025-10-10", "接力赛", "teammate"),
        ("2026-09-15", "公司团建", "colleague"), ("2026-12-05", "运动会", "teammate"),
    ]:
        result = display(rows[3:6], day, topic)
        assert result["kind"] == kind and result["suggested"]


def test_precision_and_uncertainty():
    a, b = sample()[3:5]
    for day in ("2024-09-01", "2026-06-20", "2026-06-30"):
        assert display([a], day)["id"] == a["id"]
    assert not display([a], "2026-07-01")
    assert display([{**a, "from": None}], "2023-01-01")["suggested"]
    past = dict(b, ended=True)
    assert not display([a, past], "2026-05-01")
    assert not display([past], "2026-05-01", "比赛")
    assert display([a, past], "2026-05-01", "上课")["id"] == a["id"]
    assert display([a, past], "2026-05-01", "上课", b["id"])["id"] == b["id"]
    assert not display([a, b], "2026-05-01", "聚会")


@pytest.mark.parametrize("idx,patch", [
    (0, {"schema": "v2"}), (3, {"from": "2026-02-30"}), (3, {"kind": "other"}),
    (3, {"person": "p_bad"}), (6, {"direction": None}), (7, {"relation": "r_04"}),
    (8, {"target": None}), (7, {"basis": "ai"}), (3, {"kind": "former_colleague"}),
])
def test_invalid(idx, patch):
    rows = sample()
    rows[idx].update(patch)
    with pytest.raises(ValueError):
        validate(rows)


def test_extensions_and_order():
    rows = sample()
    rows[6].update(direction="from_me", extension=True)
    assert validate(rows + [{"type": "future"}]) == 1
    with pytest.raises(ValueError):
        validate([*rows[:3], rows[7], *rows[3:7]])

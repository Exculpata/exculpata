"""Decimal conservation, conditional commingling and supported ownership bounds."""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal

import pytest

from tests.omega_crucible_case import PAGES, bank, csv_bytes
from tests.omega_crucible_media import digest
from tests.test_review_tools import CleanScanner


def _compile(kind, pages):
    from case_intelligence.discovery_forensics import inspect_artifact

    raw = bank(kind, pages)
    report = inspect_artifact(f"statement.{kind}", raw, scanner=CleanScanner())
    result = report["statement"]
    assert result["sha256"] == digest(raw)
    return result


@pytest.mark.parametrize("kind", ["csv", "xlsx", "pdf"])
def test_exact_conservation_and_source_mapping(kind):
    result = _compile(kind, PAGES)
    assert result["balanced"] is True and result["gaps"] == []
    assert [Decimal(item["amount"]) for item in result["entries"]] == [
        Decimal("1250"), Decimal("-50.01"), Decimal("-1250"), Decimal("0.01")]
    assert [x["page"] for x in result["entries"]] == [1, 1, 2, 2]
    assert Decimal(result["closing"]) == Decimal("50") and Decimal(result["opening"]) == 100
    assert "reference T31" in result["entries"][0]["description"]
    for row in result["entries"]:
        assert row["sha256"] == result["sha256"] and row["currency"] == "USD"
        assert row["row"] > 0
        if kind == "pdf":
            x, y, end_x, end_y = row["bbox"]
            assert 0 <= x < end_x <= 800 and 0 <= y < end_y <= 850


@pytest.mark.parametrize("kind", ["csv", "xlsx", "pdf"])
@pytest.mark.parametrize("page,row,col,value", [
    (0, 3, 4, "1350.01"), (0, 5, 2, "50.O1 DR"), (0, 6, 4, "1299.98"),
    (1, 2, 4, "1300.00"), (1, 3, 5, "EUR"), (1, 4, 2, "1.00"),
    (1, 5, 4, "50.01"), (1, 0, 1, "Page 3 of 3"),
])
def test_every_break_is_an_explicit_cited_discontinuity(kind, page, row, col, value):
    pages = deepcopy(PAGES)
    pages[page][row][col] = value
    result = _compile(kind, pages)
    assert result["balanced"] is False
    assert any(issue["kind"] == "accounting_discontinuity" and issue["sha256"] == result["sha256"]
               and issue["page"] >= 1 and issue["row"] >= 1 and issue["reason"] for issue in result["gaps"])


def test_period_gap_survives_two_internally_balanced_statements():
    from case_intelligence.flow_ledger import reconcile_statements

    first = _compile("csv", PAGES)
    later = deepcopy(PAGES)
    for page in later:
        for row in page:
            row[0] = row[0].replace("2031-04", "2031-05")
    second = _compile("xlsx", later)
    result = reconcile_statements([first, second])
    gap, = result["gaps"]
    assert gap["kind"] == "accounting_discontinuity"
    assert set(gap["sources"]) == {first["sha256"], second["sha256"]}


@pytest.mark.parametrize("model,expected", [("LIBR", "40.00"), ("FIFO", "20.00"), ("LIFO", "0.00")])
def test_commingling_never_replenishes_exhausted_traced_funds(model, expected):
    from case_intelligence.flow_ledger import trace_funds

    rows = [("100.00", False), ("60.00", True), ("-120.00", False), ("50.00", False), ("-20.00", False)]
    sha = digest(csv_bytes(rows))
    events = [dict(amount=value, traced=flag, sha256=sha, row=i, currency="USD")
              for i, (value, flag) in enumerate(rows, 1)]
    trace = trace_funds(events, model=model)
    assert trace["model"] == model and trace["conditional"] is True and trace["assumptions"]
    assert Decimal(trace["remaining"]) == Decimal(expected)
    assert [step["row"] for step in trace["steps"]] == [1, 2, 3, 4, 5]
    assert all(step["sha256"] == sha for step in trace["steps"])


@pytest.mark.parametrize("change", [dict(currency="EUR"), dict(sha256=""), dict(amount="NaN"), dict(amount="-500")])
def test_tracing_stops_at_unreconciled_input(change):
    from case_intelligence.flow_ledger import trace_funds

    seed = dict(amount="90", traced=True, currency="USD", sha256=digest(b"90"), row=1)
    next_row = {**seed, "row": 2, "amount": "-40", "traced": False, **change}
    with pytest.raises(ValueError):
        trace_funds([seed, next_row], model="LIBR")


@pytest.mark.parametrize("split,issued,right,convertible,pool,low,high", [
    ("2", "0", "0", "0", "0", "10", "10"),
    ("2", "200", "0", "0", "0", "5", "5"),
    ("1", "0", "20", "0", "0", "10", "25"),
    ("1", "0", "0", "20", "0", "10", "25"),
    ("1", "0", "0", "0", "30", "10", "40"),
])
def test_multihop_conditional_percentage_has_replayable_inputs(split, issued, right, convertible, pool, low, high):
    from case_intelligence.flow_ledger import ownership_bounds

    rows = [
        dict(owner="Reed", issuer="Juniper", shares="50", outstanding="100", sha256=digest(b"50/100"), row=1),
        dict(owner="Juniper", issuer="Aster", shares="10", outstanding="100", split=split,
             issued=issued, options=right, convertible=convertible, unknown_pool=pool, row=2),
    ]
    rows[1]["sha256"] = digest(csv_bytes([rows[1].values()]))
    result = ownership_bounds(rows)
    assert Decimal(result["lower_percent"]) * 2 == Decimal(low)
    assert Decimal(result["upper_percent"]) * 2 == Decimal(high)
    assert result["conditional"] is True and result["assumptions"]
    assert [x["sha256"] for x in result["sources"]] == [row["sha256"] for row in rows]

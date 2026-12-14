"""Explicit premises and conservative funds and ownership intervals."""
from decimal import Decimal, localcontext
from fractions import Fraction

import pytest

from tests.omega_crucible_media import digest


def event(row, amount, traced=False, **values):
    return {"sha256": digest(b"synthetic"), "page": 2, "row": row, "currency": "USD",
            "amount": amount, "traced": traced, **values}


@pytest.mark.parametrize("model", ("LIBR", "FIFO", "LIFO"))
def test_every_step_conserves_totals_including_multiple_tagged_deposits(model):
    from case_intelligence.flow_ledger import trace_funds

    events = [event(1, "101.01"), event(2, "40.05", True), event(3, "-140.00"),
              event(4, "42.09", True), event(5, "500"), event(6, "-1")]
    with localcontext() as context:
        context.prec = 3
        result = trace_funds(events, model=model)
    total = Decimal(0)
    tagged = Decimal(0)
    for step, item in zip(result["steps"], events, strict=True):
        total += Decimal(item["amount"])
        if item["traced"]:
            tagged += Decimal(item["amount"])
        assert step["page"] == 2 and step["row"] == item["row"] and step["sha256"] == item["sha256"]
        assert Decimal(step["balance"]) == total
        assert 0 <= Decimal(step["remaining"]) <= min(total, tagged)
        assert Decimal(step["remaining"]) + Decimal(step["spent_traced"]) == tagged
    assert result["steps"][-1]["remaining"] == result["remaining"]
    assert Decimal(result["remaining"]) == {"LIBR": Decimal("43.15"), "FIFO": Decimal("42.15"),
                                             "LIFO": Decimal("42.09")}[model]


@pytest.mark.parametrize("bad", [
    {"amount": 3.3}, {"amount": "1e3"}, {"amount": True}, {"traced": "false"}, {"traced": 1},
    {"page": 0}, {"row": True}, {"row": 1}, {"sha256": "0" * 63}, {"gaps": ["missing row"]},
    {"amount": "-1", "traced": True}, {"amount": "140.00", "balance": "140.00"},
])
def test_no_fabricated_number_or_unreconciled_premise(bad):
    from case_intelligence.flow_ledger import trace_funds

    with pytest.raises(ValueError):
        trace_funds([event(1, "50", True), {**event(2, "1"), **bad}], model="FIFO")


def holding(row=1, owner="A", issuer="B", **values):
    return dict({"sha256": digest(b"Cap"), "page": 1, "row": row, "owner": owner,
                 "issuer": issuer, "shares": "1", "outstanding": "3"}, **values)


def test_percentage_rounding_is_outward_with_exact_fraction_receipt():
    from case_intelligence.flow_ledger import ownership_bounds

    items = [holding(), holding(2, "B", "C", options="1", convertible="1", issued="4", split="2", unknown_pool="2")]
    result = ownership_bounds(items)
    lower = Fraction(1, 3) * Fraction(2, 10) * 100
    upper = Fraction(1, 3) * Fraction(6, 12) * 100
    assert Fraction(result["lower_percent"]) <= lower <= upper <= Fraction(result["upper_percent"])
    assert Fraction(result["exact_lower_percent"]) == lower and Fraction(result["exact_upper_percent"]) == upper
    assert all(item["page"] and item["row"] and item["sha256"] for item in result["sources"])


@pytest.mark.parametrize("change", [
    {"owner": "C"}, {"issuer": "A"}, {"issuer": "B"}, {"shares": "-1"}, {"outstanding": "0"},
    {"issued": "two"}, {"options": "NaN"}, {"unknown_pool": "9"}, {"convertible": "2e2"},
    {"split": "0"}, {"split": "1/0"}, {"sha256": ""}, {"owner": ""}, {"shares": "4"},
])
def test_cyclic_noncontiguous_or_unsupported_holdings_do_not_yield_bounds(change):
    from case_intelligence.flow_ledger import ownership_bounds

    with pytest.raises(ValueError):
        ownership_bounds([holding(), {**holding(2, "B", "C"), **change}])

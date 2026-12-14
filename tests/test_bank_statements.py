"""Accounting inputs must be explicit, conserved and reproducible across source formats."""
from copy import deepcopy
from decimal import Decimal, localcontext

import pytest

from case_intelligence.discovery_forensics import inspect_artifact
from tests.omega_crucible_case import PAGES, bank
from tests.omega_crucible_media import digest
from tests.test_review_tools import CleanScanner


def compile_rows(pages, fmt="csv"):
    raw = bank(fmt, pages)
    report = inspect_artifact(f"item.{fmt}", raw, scanner=CleanScanner())
    statement = report["statement"]
    assert statement["sha256"] == digest(raw)
    return statement


@pytest.mark.parametrize("fmt", ("csv", "xlsx", "pdf"))
def test_reordered_columns_preamble_running_negative_and_row_anchors(fmt):
    data = [
        ["Synthetic statement", "Page 1 of 1"], ["Values in dollars"],
        ["Currency", "Balance", "Details", "Date", "CR", "DR"],
        ["USD", "(50.00)", "Beginning balance"],
        ["USD", "-43.05", "Blue Gate", "2031-04-07", "6.95"],
        ["", "", "receipt"],
        ["Currency", "Balance", "Details", "Date", "CR", "DR"],
        ["USD", "-47.05", "Service charge", "2031-04-08", "", "4 DR"],
        ["USD", "47.05 DR", "Ending balance"],
        ["Page 1 of 1"],
    ]
    result = compile_rows([data], fmt)
    assert result["balanced"] and not result["gaps"]
    page, = result["pages"]
    assert Decimal(page["debits"]) == 4 and Decimal(page["credits"]) == Decimal("6.95")
    row, fee = result["entries"]
    assert row["description"] == "Blue Gate receipt" and fee["row"] == 8
    assert row["continuations"][0]["row"] == 6
    if fmt == "xlsx":
        assert row["sheet"] == "Period 1"
    if fmt == "pdf":
        assert row["bbox"][1] < row["continuations"][0]["bbox"][1]


@pytest.mark.parametrize("change", [
    "page_total", "page_order", "dated_open", "repeated_closing", "conflict_open", "missing_open",
    "extra_amount", "damaged_credit", "repeated_credit", "currency", "dr_as_credit", "negative_credit",
    "unreadable_balance", "credit_in_debit", "unpaired", "currency_symbol", "formula", "date", "date_order",
])
def test_an_unverified_book_cannot_be_certified(change):
    pages = deepcopy(PAGES)
    first, second = pages
    if change == "page_total":
        second[0][1] = "Page 2 of 3"
    elif change == "page_order":
        second[0][1] = "Page 1 of 2"
    elif change == "dated_open":
        first[2][0] = "invalid-date"
    elif change == "repeated_closing":
        second.append(second[-1])
    elif change == "conflict_open":
        first.insert(3, ["", "Opening balance", "", "", "110.00", "USD"])
    elif change == "missing_open":
        del first[2]
    elif change == "extra_amount":
        first[3][2] = "0.01 DR"
    elif change == "damaged_credit":
        first[3][3] = "12,50.00"
    elif change == "repeated_credit":
        first[1].append("CR")
    elif change == "currency":
        first[3][5] = ""
    elif change == "dr_as_credit":
        first[3][3] = "1250 DR"
    elif change == "negative_credit":
        first[3][3] = "(1250.00)"
    elif change == "unreadable_balance":
        first[3][4] = "1.35e3"
    elif change == "credit_in_debit":
        first[5][2] = "50.01 CR"
    elif change == "unpaired":
        first.insert(3, ["", "unmatched continuation"])
    elif change == "currency_symbol":
        first[3][3] = "€1250.00"
    elif change == "formula":
        first[3][3] = "=1250"
    elif change == "date":
        second[3][0] = "2031-02-29"
    elif change == "date_order":
        second[3][0] = "2031-03-31"
    result = compile_rows(pages)
    assert not result["balanced"] and result["gaps"]
    assert all(gap["page"] and gap["row"] and gap["sha256"] == result["sha256"] for gap in result["gaps"])


def test_precision_is_independent_of_caller_context():
    with localcontext() as context:
        context.prec = 3
        result = compile_rows(PAGES)
        assert result["balanced"] and Decimal(result["closing"]) == 50


def test_missing_sheet_with_consistent_remaining_balance_still_a_gap():
    pages = deepcopy(PAGES[:1])
    result = compile_rows(pages, "xlsx")
    assert not result["balanced"] and "page" in str(result["gaps"]).lower()


def test_two_ledgers_never_blend_across_currency_even_at_zero():
    rows = [["Value date", "Narrative", "Amount", "Running balance", "CCY"],
            ["", "Opening balance", "", "0.00", "USD"],
            ["2031-01-01", "fee", "20.00 CR", "20.00", "USD"],
            ["2031-01-02", "refund", "-20.00", "0.00", "USD"],
            ["", "Closing balance", "", "0.00", "USD"]]
    assert compile_rows([rows])["balanced"]
    rows[2][4] = "EUR"
    assert not compile_rows([rows])["balanced"]


def test_exact_break_does_not_manufacture_a_reconciled_running_value():
    pages = deepcopy(PAGES)
    pages[0][3][4] = "1350.01"
    result = compile_rows(pages)
    assert result["entries"][0]["balance"] == "1350.01"
    assert any(g["row"] == 4 and Decimal(g["expected"]) == 1350 and Decimal(g["observed"]) == Decimal("1350.01")
               for g in result["gaps"])


@pytest.mark.parametrize("day,balanced", [("2031-02-01", True), ("2031-02-02", False), ("2031-01-31", False)])
def test_period_endpoints_are_verified_independently_of_amounts(day, balanced):
    from case_intelligence.flow_ledger import reconcile_statements

    def period(first, last):
        return compile_rows([[["Date", "Details", "Amount", "Balance", "CCY"],
                              [first, "Opening balance", "", "50", "USD"],
                              [last, "Closing balance", "", "50", "USD"]]])

    first = period("2031-01-01", "2031-01-31")
    second = period(day, "2031-02-28")
    assert first["period_end"] == "2031-01-31" and second["period_start"] == day
    report = reconcile_statements([first, second])
    assert report["balanced"] is balanced
    if not balanced:
        gap, = report["gaps"]
        assert gap["closing_at"]["row"] == 3 and gap["opening_at"]["row"] == 2


def test_report_does_not_place_a_transaction_outside_the_printed_period():
    pages = deepcopy(PAGES)
    pages[0][2][0] = "2031-04-02"
    assert not compile_rows(pages)["balanced"]


def test_disclaimer_must_not_hide_a_dated_row_before_the_table():
    pages = deepcopy(PAGES)
    pages[0].insert(1, ["2031-04-01", "Unresolved", "90"])
    assert not compile_rows(pages)["balanced"]


def test_ambiguous_sign_does_not_supply_a_calculation_input():
    pages = deepcopy(PAGES)
    pages[1][3][2] = "(-1,250.00)"
    assert not compile_rows(pages)["balanced"]

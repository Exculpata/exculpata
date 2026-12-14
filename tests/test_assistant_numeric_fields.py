"""The gap between adjacent delimited cells cannot become an invented integer."""
from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256

import pytest

from case_intelligence.case_assistant import verify_assistant_answer
from case_intelligence.case_assistant_eval import EvalDocument, InMemoryEvalBackend
from case_intelligence.case_assistant_tools import MatterToolRuntime, SourcePage, SourceSummary
from case_intelligence.case_assistant_verification import extract_nums


@pytest.mark.parametrize("text,present,absent", [
    ("Rebate,10,,425,USD", {"10", "425"}, {"10425"}),
    ("Fee,-7,,150,USD", {"-7", "150"}, {"-7150", "7150", "7"}),
    ("8,,,125", {"8", "125"}, {"8125"}),
    ("Rows 8,12,19", {"8", "12", "19"}, {"81219"}),
    ("Balance 1,234,567.80", {"1234567.8"}, {"1", "234", "567.8"}),
    ("Fee ($1,250.00)", {"-1250"}, {"1", "250", "1250"}),
    ("Transfer,2029-03-22,,126,USD", {"2029-03-22", "126"}, {"2029-03-22126"}),
    ("Clock 10:22:31,,5", {"10:22:31", "5"}, {"10:22:315"}),
    ("($10,,425)", {"10", "425"}, {"-10425", "10425"}),
])
def test_only_conventional_grouping_can_join_digits(text, present, absent):
    numbers = extract_nums(text)
    assert present <= numbers and not numbers & absent


@pytest.mark.parametrize("values,total,accepted", [
    (["10", "425"], "435", True),
    (["10425"], "10425", False),
    (["10", "4251"], "4261", False),
    (["1234"], "1234", False),
    (["1", "234"], "235", True),
    (["1250.5"], "1250.5", True),
])
def test_verified_receipt_separates_actual_csv_cells_and_retains_quoted_thousands(values, total, accepted):
    text = 'entry,credit,debit,balance,currency\nRebate,10,,425,USD\nFee,1,234,"1,250.50",USD'
    page = SourcePage(1, "Table", text, "v1", sha256(text.encode()).hexdigest())
    doc = EvalDocument(SourceSummary("sheet", "entries.csv", "csv", "ready", 1), (page,))
    runtime = MatterToolRuntime("ledger", "synthetic", InMemoryEvalBackend("ledger", [doc]))
    runtime.invoke("read_source", {"document_id": "sheet"})
    ref, = runtime.inspected_refs
    inputs = [{"label": "Amount", "value": value, "source_refs": [asdict(ref)]} for value in values]
    receipt = runtime.invoke("calculate", {"operation": "sum", "inputs": inputs})
    row = dict(text=f"Selected amount {total}", citations=[asdict(ref)], calculation_ids=[receipt["receipt_id"]])
    result = verify_assistant_answer({"findings": [row], "answerable": True}, runtime,
                                     {("sheet", "Table", "v1"): text}, (), turns_used=3,
                                     budget_exhausted=False, elapsed_ms=1)
    assert bool(result.receipts) is accepted
    assert result.answerable is accepted
    assert (result.omitted_findings == 0) is accepted


def test_application_rendered_rows_keep_grouped_amounts_separate_from_column_labels():
    # The application already expands a CSV row into numbered fields before indexing.
    cells = "Row 2: 1: Freight | 2: $1,250.50 | 3: ($2,000.00)"
    values = extract_nums(cells, source_name="entries.csv")
    assert "1250.5" in values and "-2000" in values
    assert values == {"1250.5", "-2000"}


def test_malformed_raw_csv_cannot_ground_an_unquoted_total():
    assert not extract_nums('fee,"10,425', source_name="raw.csv")

"""Synthetic review regressions for the solver and trial boundaries at 1b66016."""
from hashlib import sha256

import pytest

from case_intelligence.case_assistant_ledger import ledger_from_spans
from case_intelligence.flow_ledger import reconcile_flows
from case_intelligence.movement_solver import disclosure_core, solve_movement
from case_intelligence.production_delta import compare_productions
from case_intelligence.trial_chapters import witness_drift
from case_intelligence.trial_theory import compile_matrix, stress_test_theory
from tests.test_singularity_gauntlet_case_engine import charge, span
from tests.test_singularity_gauntlet_solvers import _A, _B, _MOVES, _SHARES, _WIRE, _span
from tests.test_trial_review import get_review, linked as linked


def test_invalid_duplicate_event_withholds_the_other_observation():
    result = solve_movement([
        _span("original", _MOVES + _A + "\n" + _B),
        _span("supplement", _MOVES + _B.replace("05:31:00Z", "05:31:00")),
    ])
    assert [e["event_id"] for e in result["events"]] == ["a"]
    assert not result["proofs"]
    assert {e["ref"]["document_id"] for e in result["unresolved"]} == {"original", "supplement"}


def test_fractional_legs_do_not_accumulate_whole_second_penalties():
    # At ten meters per second these legs take about 2.22 and 1.11 s.
    # The middle window admits 2.5 s. Separately rounding each leg adds a false conflict.
    first = "a,gps,Reed,2025-01-01T00:00:00Z,,0,0,0,0,36,1,r"
    middle = "b,gps,Reed,2025-01-01T00:00:02Z,,1,0,0.0002,0,36,2,r"
    last = "c,gps,Reed,2025-01-01T00:00:04Z,,0,0,0.0003,0,36,3,r"

    def check(final):
        return solve_movement([_span("track", _MOVES + "\n".join([first, middle, final]))])

    feasible = check(last)
    assert len(feasible["events"]) == 3 and not feasible["proofs"]
    (conflict,) = check(last.replace("0.0003", "0.0004"))["proofs"]
    assert conflict["event_ids"] == ["a", "b", "c"]
    assert conflict["extra_seconds"] == 1
    assert sum(edge["upper"] for edge in disclosure_core(conflict)["constraints"]) == -1


def test_disclosure_rejects_bounds_outside_portable_integer_range():
    data = _MOVES + "\n".join(row.replace(",120,", ",0.000000000001,") for row in (_A, _B))
    (conflict,) = solve_movement([_span("track", data)])["proofs"]
    with pytest.raises(ValueError):
        disclosure_core(conflict)


@pytest.mark.parametrize("incomplete", [
    "date,from_account,to_account,amount,transaction_id\n2025-01-01,Blue,Green,100,Q1",
    "from_account,to_account,amount,currency,transaction_id\nBlue,Green,100,USD,Q1",
], ids=["missing-currency", "missing-date"])
def test_incomplete_confirmation_does_not_resolve_a_conflicting_destination(incomplete):
    spans = [
        _span("wire", _WIRE + "2025-01-01,Blue,Red,100,USD,Q1"),
        _span("copy", incomplete),
    ]
    assert not reconcile_flows(spans)["transfers"]
    series, gaps, receipts = ledger_from_spans(spans)
    assert gaps and not series and not receipts


def test_standalone_unlabeled_cash_series_is_separate_from_the_wire_graph():
    spans = [_span("ledger", "date,from_account,to_account,amount,transaction_id\n2025-01-01,A,B,100,Q1")]
    assert not reconcile_flows(spans)["transfers"]
    series, _, _ = ledger_from_spans(spans)
    assert [(s["account"], s["balance"]) for s in series] == [("A", "-100"), ("B", "100")]


def test_carried_denominator_keeps_the_original_and_split_locators():
    graph = reconcile_flows([
        _span("initial", _SHARES + "2025-01-01,Reed,Crestline,A,30,100,,"),
        _span("split", _SHARES + "2025-01-02,Reed,Crestline,A,,,2,"),
        _span("amended", _SHARES + "2025-01-03,Reed,Crestline,A,50,,,"),
    ])
    last = graph["holdings"][-1]
    assert last["percent"] == "25"
    assert {ref["document_id"] for ref in last["refs"]} == {"initial", "split", "amended"}


def test_repeated_label_can_confirm_one_digest_and_replace_another():
    def occurrence(delivery, text):
        return dict(production=delivery, label="CH0001", sha256=sha256(text).hexdigest())

    first = occurrence("one", b"original")
    second = occurrence("two", b"amended")
    third = occurrence("three", b"original")
    result = compare_productions([first, second], [third], {"chapter": [second["sha256"]]})
    assert result["confirmations"] == ["CH0001"]
    assert result["mutations"] == [dict(label="CH0001", before=second, after=third)]
    assert result["stale"] == ["chapter"]


@pytest.mark.parametrize("label", ["../CH01", "..\\CH01", "CH\u202e01", "CH\x0001"])
def test_production_label_rejects_paths_and_invisible_controls(label):
    with pytest.raises(ValueError):
        compare_productions([], [dict(label=label, sha256="a" * 64)])


def test_copy_of_charging_original_is_not_independent_discovery_support():
    source = charge()
    copy = span("copy", source["excerpt"], original_sha256=source["original_sha256"])
    matrix = compile_matrix([source, copy])
    assert not matrix[0]["supporting"] and matrix[0]["gaps"]
    assert not stress_test_theory(matrix, "No van arrived.")["branches"]


def test_non_event_assertion_cannot_ground_trial_review(linked):
    client, backend, matter, _ = linked
    service = backend.bench.assertion_service(matter)
    (event,), _ = service.list(matter.matter_id, backend.actor_id)
    assert get_review(client, matter)["chapters"]
    service.update(matter.matter_id, backend.actor_id, event["assertion_id"],
                   expected_revision=event["revision"], record_type="assertion",
                   title=event["title"], statement=event["statement"])
    result = get_review(client, matter)
    assert not result["chapters"] and not result["accounts"]
    assert not result["matrix"][0]["supporting"]


def test_unzoned_seconds_do_not_create_a_quantity_change():
    result = witness_drift([
        span("call", "At 10:15:14."),
        span("report", "At 10:15:17.", recorded_at="2026-09-03T01:00:00Z"),
    ])
    assert result["gaps"] and not result["changes"]


def test_repeated_description_cannot_be_the_first_after_report_exposure():
    result = witness_drift([
        span("call", "A red van and a blue van arrived."),
        span("report", "After reading the report I saw a red van.", recorded_at="2026-09-03T01:00:00Z"),
    ])
    assert not result["changes"]

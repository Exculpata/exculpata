"""Synthetic Crestline and Harbor location, communications and financial challenges."""

from decimal import Decimal
import hashlib

import pytest


def _span(key, text):
    return dict(
        document_id=key,
        source_name=f"{key}.csv",
        source_version_id=f"{key}.v1",
        location="Page 1",
        text=text,
        excerpt_digest=hashlib.sha256(text.encode()).hexdigest(),
    )


def _core(edges):
    from case_intelligence.movement_solver import minimal_core

    return minimal_core([dict(left=a, right=b, upper=w) for a, b, w in edges])


def test_nonlocal_infeasibility_retains_only_the_three_joint_causes():
    edges = [("a", "b", -1), ("b", "c", -2), ("c", "a", 2), ("a", "c", 10)]
    assert set(_core(edges)) == {0, 1, 2}
    for i in range(3):
        assert _core(edges[:i] + edges[i + 1 :]) == []


def test_zero_slack_cycle_even_beyond_binary_float_precision():
    large = 2**60
    assert _core([("a", "b", -large), ("b", "c", -1), ("c", "a", large + 1)]) == []
    assert len(_core([("a", "b", -large), ("b", "c", -1), ("c", "a", large)])) == 3


def test_antimeridian_short_arc_uses_decimal_meters():
    from case_intelligence.movement_solver import haversine_m

    meters = haversine_m("0", "179.999", "0", "-179.999")
    assert isinstance(meters, Decimal)
    assert Decimal("222.38") < meters < Decimal("222.40")


def test_antipode_and_pole_have_no_singularity():
    from case_intelligence.movement_solver import haversine_m

    assert 20015000 < haversine_m("0", "0", "0", "180") < 20015200
    assert haversine_m("90", "15", "90", "-98") == 0


def test_coordinates_outside_earth_rejected_before_distance():
    from case_intelligence.movement_solver import haversine_m

    for x in ("90.01", "NaN", "-Infinity", "", "1e1000000000"):
        with pytest.raises(ValueError):
            haversine_m(x, "0", "0", "0")


_MOVES = "event_id,channel,subject,timestamp,zone,skew_s,lat,lon,radius_m,max_kph,sequence,handle\n"
_A = "a,gps,Reed,2025-11-02T05:30:00Z,,0,0,0,0,120,1,r"
_B = "b,atm,Reed,2025-11-02T05:31:00Z,,0,1,0,0,120,2,r"


def _travel(*rows):
    from case_intelligence.movement_solver import solve_movement

    return solve_movement([_span(str(i), _MOVES + row) for i, row in enumerate(rows)])


def test_physical_incompatibility_carries_speed_clock_and_minimal_proof():
    (proof,) = _travel(_B, _A)["proofs"]
    assert proof["event_ids"] == ["a", "b"]
    assert 3230 < proof["extra_seconds"] < 3300
    assert 6600 < Decimal(proof["required_kph"]) < 6700
    edges = [(e["left"], e["right"], e["upper"]) for e in proof["constraints"]]
    assert len(edges) == len(_core(edges)) == 3
    assert {r["document_id"] for e in proof["constraints"] for r in e["refs"]} == {
        "0",
        "1",
    }


def test_explicit_offset_and_zulu_clock_collapse_to_same_instant():
    same = _A.replace("a,gps", "c,cdr").replace("05:30:00Z", "01:30:00-04:00")
    result = _travel(same, _A)
    assert len({e["epoch"] for e in result["events"]}) == 1
    assert len(result["events"]) == 2 and not result["proofs"]


def test_fall_back_fold_without_offset_cannot_supply_conflict():
    result = _travel(_A, _B.replace("05:31:00Z,", "01:31:00,America/New_York"))
    assert not result["proofs"] and "ambiguous" in str(result["gaps"]).lower()


def test_nonexistent_spring_clock_is_quarantined():
    result = _travel(_B.replace("11-02T05:31:00Z,", "03-09T02:31:00,America/New_York"))
    assert not result["proofs"] and "nonexistent" in str(result["gaps"]).lower()


def test_no_zone_no_inference_even_next_to_zoned_event():
    result = _travel(_A, _B.replace("Z", ""))
    assert not result["proofs"] and "zone" in str(result["gaps"]).lower()


def test_opposite_skew_extremes_make_trip_feasible():
    result = _travel(_A.replace(",,0,", ",,1700,"), _B.replace(",,0,", ",,1700,"))
    assert not result["proofs"] and len(result["events"]) == 2


def test_location_error_discs_overlap():
    result = _travel(
        _A.replace(",0,120", ",60000,120"), _B.replace(",0,120", ",60000,120")
    )
    assert not result["proofs"] and len(result["events"]) == 2


def test_cell_tower_is_not_a_device_position():
    outcome = _travel(_A, _B.replace("atm", "tower"))
    assert not outcome["proofs"] and "tower" in str(outcome["gaps"]).lower()


def test_handle_collision_is_a_lead_never_subject_identity():
    outcome = _travel(_A, _B.replace("Reed", "Shore"))
    assert not outcome["proofs"] and "handle" in {
        lead["kind"] for lead in outcome["leads"]
    }


def test_message_burst_silence_missing_sequence_and_raw_clock():
    rows = [
        f"s{seq},sms,Reed,2025-11-02T{clock}Z,,0,,,,,{seq},r"
        for seq, clock in [
            (8, "19:30:00"),
            (2, "06:30:02"),
            (1, "06:30:00"),
            (3, "06:30:05"),
        ]
    ]
    outcome = _travel(*rows)
    assert [e["timestamp"] for e in outcome["events"]] == sorted(
        r.split(",")[3] for r in rows
    )
    assert {"burst", "silence", "sequence_gap"} <= {
        lead["kind"] for lead in outcome["leads"]
    }
    assert all(lead["refs"] for lead in outcome["leads"])


_WIRE = "date,from_account,to_account,amount,currency,transaction_id\n"
_SHARES = "date,owner,issuer,share_class,position,outstanding,split,unknown_pool\n"
_W = "2025-01-01,Reed,Crestline,0.00000017,USD,w1"
_S = "2025-01-01,Reed,Crestline,A,50,100,,"
_T = "2025-01-01,Crestline,Harbor,A,30,100,,"


def _graph(*sources):
    from case_intelligence.flow_ledger import reconcile_flows

    return reconcile_flows([_span(str(i), text) for i, text in enumerate(sources)])


def _stake(graph, owner="Reed", issuer="Harbor"):
    return next(
        x for x in graph["ownership"] if x["owner"] == owner and x["issuer"] == issuer
    )


def test_multihop_interest_has_replayable_upstream_edges():
    graph = _graph(_SHARES + _S, _SHARES + _T)
    stake = _stake(graph)
    assert Decimal(stake["percent"]) == 15
    nodes = {r["receipt_id"]: r for r in graph["receipts"]}
    assert len(nodes) == len(graph["receipts"])

    def leaves(key, visited):
        assert key not in visited
        node = nodes[key]
        found = set()
        for item in node["inputs"]:
            if item["receipt_id"]:
                assert nodes[item["receipt_id"]]["result"] == item["value"]
                found.update(leaves(item["receipt_id"], visited | {key}))
            else:
                found.update(r["document_id"] for r in item["source_refs"])
        return found

    assert leaves(stake["receipt_id"], set()) == {"0", "1"}


def test_direct_and_indirect_interests_are_added_once():
    graph = _graph(_SHARES + "\n".join([_T, "2025-01-01,Reed,Harbor,A,3,100,,", _S]))
    assert Decimal(_stake(graph)["percent"]) == 18


def test_cross_class_denominators_are_not_combined():
    graph = _graph(_SHARES + _S + "\n2025-01-01,Reed,Crestline,B,3,10,,")
    assert {(h["share_class"], h["percent"]) for h in graph["holdings"]} == {
        ("A", "50"),
        ("B", "30"),
    }


def test_split_and_dilution_are_date_ordered():
    graph = _graph(
        _SHARES
        + "\n".join(
            [
                "2025-02-01,Reed,Crestline,A,,250,,",
                _S,
                "2025-01-02,Reed,Crestline,A,,,2,",
            ]
        )
    )
    assert [
        (h["position"], h["outstanding"], h["percent"]) for h in graph["holdings"]
    ] == [
        ("50", "100", "50"),
        ("100", "200", "50"),
        ("100", "250", "40"),
    ]


def test_redacted_position_has_bounds_never_inherits_prior_snapshot():
    graph = _graph(_SHARES + _S + "\n2025-02-01,Reed,Crestline,A,REDACTED,100,,20")
    last = graph["holdings"][-1]
    assert last["percent"] is None and last["position"] is None
    assert (last["min_possible"], last["max_possible"]) == ("0", "20")
    assert graph["gaps"] and _stake(graph, issuer="Crestline")["percent"] is None


def test_ownership_cycle_is_an_explicit_gap():
    graph = _graph(_SHARES + _T + "\n2025-01-01,Harbor,Crestline,A,70,100,,")
    assert "cycl" in str(graph["gaps"]).lower()
    assert not any(x["owner"] == x["issuer"] for x in graph["ownership"])


def test_confirmations_retain_both_citations_but_one_movement():
    (one,) = _graph(_WIRE + _W, _WIRE + _W)["transfers"]
    assert one["amount"] == "0.00000017"
    assert {r["document_id"] for r in one["refs"]} == {"0", "1"}


def test_same_confirmation_id_conflicting_destination_withholds_both():
    graph = _graph(_WIRE + _W, _WIRE + _W.replace("Crestline", "Harbor"))
    assert not graph["transfers"] and "conflict" in str(graph["gaps"]).lower()


def test_ordered_three_account_round_trip_keeps_every_wire():
    graph = _graph(
        _WIRE
        + "\n".join(
            [
                "2025-01-03,Harbor,Reed,0.00000017,USD,w3",
                _W,
                "2025-01-02,Crestline,Harbor,0.00000017,USD,w2",
            ]
        )
    )
    (cycle,) = graph["cycles"]
    assert cycle["transaction_ids"] == ["w1", "w2", "w3"]
    assert len(graph["transfers"]) == 3 and cycle["refs"]


def test_no_round_trip_across_currency_without_conversion():
    graph = _graph(_WIRE + _W + "\n2025-01-02,Crestline,Reed,0.00000017,EUR,w2")
    assert len(graph["transfers"]) == 2 and not graph["cycles"]


def test_one_byte_change_invalidates_only_dependent_paths():
    before = _graph(_SHARES + _S, _SHARES + _T, _WIRE + _W)
    after = _graph(_SHARES + _S.replace("50", "51"), _SHARES + _T, _WIRE + _W)
    assert _stake(before)["receipt_id"] != _stake(after)["receipt_id"]
    assert (
        _stake(before, owner="Crestline")["receipt_id"]
        == _stake(after, owner="Crestline")["receipt_id"]
    )
    assert before["transfers"] == after["transfers"]


def test_changed_text_under_old_digest_rejected():
    from case_intelligence.flow_ledger import reconcile_flows

    source = _span("wire", _WIRE + _W)
    with pytest.raises(ValueError, match="digest"):
        reconcile_flows([{**source, "text": source["text"].replace("17", "18")}])

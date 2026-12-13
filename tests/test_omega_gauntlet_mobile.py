"""Mobile provenance, regional uncertainty and bounded exact temporal ordering."""
from __future__ import annotations

from decimal import Decimal

import pytest

from case_intelligence.discovery_forensics import inspect_artifact
from case_intelligence.movement_solver import minimal_core
from tests.omega_crucible_case import ROWS, csv_bytes, mobile, towers
from tests.omega_crucible_media import digest, workbook
from tests.test_review_tools import CleanScanner


@pytest.mark.parametrize("kind", ["sqlite", "html", "xml"])
@pytest.mark.parametrize("number", [0, 1, 2, 3, 4])
def test_device_exports_preserve_raw_flags_and_ambiguous_clocks(kind, number):
    raw = mobile(kind)
    report = inspect_artifact(f"events.{kind}", raw, scanner=CleanScanner())["mobile"]
    assert len(report["events"]) == 5
    row = report["events"][number]
    source = ROWS[number]
    assert [row[k] for k in ("id", "kind", "timestamp", "sender")] == list(source[:4])
    assert row["participants"] == list(filter(None, source[4].split("|")))
    assert row["body"] == source[5] and row["attachment"] == source[9]
    assert [row[k] for k in ("deleted", "edited", "unsent")] == [v == "1" for v in source[6:9]]
    assert row["sha256"] == digest(raw) and row["locator"]
    if number == 2:
        assert row["epoch"] is None and any(g["id"] == "j3" for g in report["gaps"])
    else:
        assert isinstance(row["epoch"], int)
    if number == 4:
        assert Decimal(row["longitude"]) == Decimal("-21.32")


def _regions(fmt="csv", **kwargs):
    rows = towers(**kwargs)
    raw = csv_bytes(rows) if fmt == "csv" else workbook([rows])
    result = inspect_artifact(f"calls.{fmt}", raw, scanner=CleanScanner())["carrier"]
    assert result["sha256"] == digest(raw)
    return result


@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
@pytest.mark.parametrize("azimuth,beam,shape", [("90", "60", "sector"), ("", "", "disc"), ("90", "", "disc")])
def test_towers_are_regions_and_macro_conflicts_have_minimal_proofs(fmt, azimuth, beam, shape):
    from case_intelligence.movement_solver import solve_regions

    report = _regions(fmt, azimuth=azimuth, beam=beam)
    first, second = report["events"]
    assert first["region"]["shape"] == shape
    assert first["region"]["max_m"] == 3000 and second["region"]["shape"] == "sector"
    assert all(event["ref"]["sha256"] == report["sha256"] and "device_position" not in event
               for event in (first, second))
    result = solve_regions([first, second], max_kph=150)
    assert "propagation" in result["assumptions"].lower()
    proof, = result["proofs"]
    assert Decimal(proof["legs"][0]["lower_m"]) > 640000
    edges = proof["constraints"]
    assert len(minimal_core(edges)) == len(edges) == 3
    assert all(type(edge["upper"]) is int and edge["refs"] for edge in edges)


@pytest.mark.parametrize("lon", ["0", "0.001", "0.049"])
def test_overlapping_sector_coverage_cannot_establish_impossibility(lon):
    from case_intelligence.movement_solver import solve_regions

    result = solve_regions(_regions(lon=lon)["events"], max_kph=60)
    assert not result["proofs"] and result["status"] == "inconclusive"


@pytest.mark.parametrize("args", [
    {"radius": ""}, {"radius": "-10"}, {"beam": "361"}, {"zone": ""}, {"azimuth": "NaN"},
])
def test_damaged_range_or_clock_cannot_become_a_zero_radius_fix(args):
    result = _regions(**args)
    assert result["gaps"] and all(g["sha256"] == result["sha256"] and g["row"] >= 3 for g in result["gaps"])
    assert not any(r["id"] == "S1" for r in result["events"])


def _event(key, begin, end, lon):
    return dict(id=key, earliest=begin, latest=end, subject="Line A",
                region=dict(shape="disc", lat="0", lon=lon, max_m=5),
                ref=dict(sha256=digest(key.encode()), row=1))


def test_exact_ordering_finds_only_feasible_permutation():
    from case_intelligence.movement_solver import solve_regions

    events = [_event("A", 0, 10, "0"), _event("C", 0, 230, "0.02"), _event("B", 5, 220, "0.01")]
    result = solve_regions(events, max_kph=36)
    assert result["order"] == ["A", "B", "C"] and not result["proofs"]


def test_all_orderings_excluded_even_when_each_pair_is_feasible():
    from case_intelligence.movement_solver import solve_regions

    events = [_event("A", 0, 125, "0"), _event("B", 0, 125, "0.01"), _event("C", 0, 125, "0.005")]
    events[2]["region"]["lat"] = "0.00866"
    for i in range(3):
        assert not solve_regions(events[:i] + events[i+1:], max_kph=36)["proofs"]
    result = solve_regions(events, max_kph=36)
    assert result["status"] == "infeasible" and result["orders_excluded"] == 6
    assert all(minimal_core(proof["constraints"]) for proof in result["proofs"])


def test_declared_order_bound_reports_an_unresolved_cluster():
    from case_intelligence.movement_solver import solve_regions

    result = solve_regions([_event(str(i), 0, 11, str(i)) for i in range(9)], max_kph=70, max_cluster=8)
    assert result["status"] == "unresolved" and not result["proofs"]
    assert "8" in str(result["gaps"]) and "9" in str(result["gaps"])

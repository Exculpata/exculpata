"""Check conditional sector bounds against independently enumerable schedules."""
from decimal import Decimal
from hashlib import sha256
from itertools import permutations
from math import radians, cos, sin, asin, sqrt
import random

import pytest

from case_intelligence.movement_solver import minimal_core


def event(key, begin, end, lon, *, lat="0", radius=20, hole=0, azimuth=None, beam=None):
    shape = dict(shape="disc", lat=lat, lon=lon, min_m=hole, max_m=radius)
    if azimuth is not None:
        shape.update(shape="sector", azimuth=azimuth, beamwidth=beam)
    return dict(subject="Blue line", earliest=begin, latest=end, id=key, region=shape,
                ref=dict(row=1, sha256=sha256(key.encode()).hexdigest()))


def solve(*items, speed=36, **options):
    from case_intelligence.movement_solver import solve_regions
    return solve_regions(items, max_kph=speed, **options)


def test_away_facing_sectors_exclude_an_order_not_excluded_by_the_enclosing_discs():
    a = event("A", 0, 0, "0", radius=4000, azimuth=270, beam=45)
    b = event("B", 120, 120, "0.04", radius=4000, azimuth=90, beam=45)
    result = solve(a, b)
    proof, = result["proofs"]
    assert Decimal(proof["legs"][0]["lower_m"]) > 4300
    assert result["status"] == "infeasible"
    for entry in (a, b):
        entry["region"]["shape"] = "disc"
        for key in ("azimuth", "beamwidth"):
            del entry["region"][key]
    assert solve(a, b)["status"] == "inconclusive"


def test_annulus_excludes_inner_radius_without_using_tower_as_a_fix():
    a = event("A", 0, 0, "0", radius=4000, hole=3500)
    b = event("B", 5, 5, "0", radius=200)
    proof, = solve(a, b)["proofs"]
    assert 3299 <= Decimal(proof["legs"][0]["lower_m"]) <= 3300


@pytest.mark.parametrize("lat,first,last", [
    ("0", "179.99999", "-179.99999"), ("90", "-115", "70"), ("-89.99999", "-20", "15")])
def test_dateline_and_poles_never_produce_false_impossibility(lat, first, last):
    a = event("A", 0, 0, first, lat=lat, radius=50)
    b = event("B", 1, 1, last, lat=lat, radius=50)
    assert solve(a, b)["status"] == "inconclusive"


@pytest.mark.parametrize("bad", [
    {"max_m": 0}, {"max_m": -1}, {"max_m": True}, {"min_m": 21}, {"lon": "NaN"}, {"lat": "92"},
    {"azimuth": 360, "shape": "sector", "beamwidth": 50}, {"beamwidth": "0", "shape": "sector", "azimuth": 2},
    {"shape": "point"}, {"shape": "sector", "azimuth": 45},
])
def test_unusable_region_has_no_travel_certificate(bad):
    a = event("A", 0, 0, "0")
    a["region"].update(bad)
    with pytest.raises(ValueError):
        solve(a, event("B", 3, 3, "3"))


@pytest.mark.parametrize("bad", [
    {"subject": "Other line"}, {"id": "B"}, {"earliest": 2}, {"ref": {}},
    {"ref": {"sha256": "x", "row": 1}}, {"latest": 5.5}, {"latest": True},
])
def test_subject_identity_time_and_source_are_mandatory(bad):
    with pytest.raises(ValueError):
        solve({**event("A", 0, 0, "0"), **bad}, event("B", 3, 3, "3"))


def test_cluster_budget_applies_to_overlap_not_dossier_population():
    events = [event(str(i), i * 120, i * 120 + 10, str(i / 1000)) for i in range(24)]
    assert solve(*events, max_cluster=3)["order"] == [str(i) for i in range(24)]


def test_later_fixed_stop_can_require_a_different_first_cluster_order():
    a, b = event("A", 0, 150, "0.01"), event("B", 0, 150, "0")
    last = event("C", 185, 185, "0.015")
    assert solve(a, b, last)["order"] == ["B", "A", "C"]


def test_nonadjacent_constraint_cannot_be_lost_in_a_large_middle_region():
    a, c = event("A", 0, 0, "0"), event("C", 20, 20, "0.02")
    b = event("B", 10, 10, "0.01", radius=2000)
    result = solve(a, b, c)
    assert result["proofs"][0]["event_ids"] == ["A", "C"]


def _lower(a, b):
    x, y = a["region"], b["region"]
    ax, ay, bx, by = map(radians, map(float, (x["lat"], x["lon"], y["lat"], y["lon"])))
    central = 2 * asin(min(1, sqrt(sin((ax - bx) / 2) ** 2 + cos(ax) * cos(bx) * sin((ay - by) / 2) ** 2)))
    return max(0, int((6_335_400 * central - x["max_m"] - y["max_m"] - 0.001) * 1000))


def _possible(order):
    stops = []
    for i, current in enumerate(order):
        earliest = max([current["earliest"] * 10_000] +
                       [stops[j] + _lower(order[j], current) for j in range(i)])
        if earliest > current["latest"] * 10_000:
            return False
        stops.append(earliest)
    return True


def test_decisions_match_brute_force_with_original_integer_constraints():
    rng = random.Random(719432)
    kinds = set()
    for n in range(2, 7):
        for _ in range(14):
            events = [event(str(i), rng.randint(0, 80), rng.randint(81, 300), str(rng.randint(-15, 15) / 1000),
                            radius=rng.randint(1, 240)) for i in range(n)]
            result = solve(*events)
            possible = any(_possible(order) for order in permutations(events))
            kinds.add(result["status"])
            if possible:
                assert result["status"] == "inconclusive" and not result["proofs"]
                assert _possible([events[int(key)] for key in result["order"]])
            else:
                assert result["status"] == "infeasible" and result["proofs"]
                for proof in result["proofs"]:
                    edges = proof["constraints"]
                    assert minimal_core(edges) == list(range(len(edges)))
                    assert sum(edge["upper"] for edge in edges) < 0
                    for i in range(len(edges)):
                        assert not minimal_core(edges[:i] + edges[i + 1:])
    assert kinds == {"infeasible", "inconclusive"}

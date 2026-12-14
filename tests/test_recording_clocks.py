"""Clock calibration is a feasible region, never an average of incompatible observations."""
from fractions import Fraction
from itertools import combinations, product
import math
import random

import pytest

from case_intelligence import recording_forensics as media
from case_intelligence.discovery_forensics import inspect_artifact


def anchor(local=0, error=0, radius=2, **extra):
    row = dict(stream="C", local_ms=local, master_ms=local + error, uncertainty_ms=radius,
               support=f"Log entry {local}", confirmed=True)
    row.update(extra)
    return row


def event(local=0, **extra):
    row = dict(stream="C", start_ms=local, end_ms=local + 100, support="Original recording, track one",
               kind="transcript")
    row.update(extra)
    return row


def oracle(rows, limit):
    """Enumerate all intersections of pairs of edges, independent of any envelope algorithm."""
    lines = [(Fraction(-r["local_ms"], 10**6), r["master_ms"] - r["local_ms"] + sign * r["uncertainty_ms"])
             for r in rows for sign in (-1, 1)]
    points = [(x, m*x + b) for (m, b), x in product(lines, (-limit, limit))]
    for (m, b), (n, d) in combinations(lines, 2):
        if m != n:
            x = (d-b)/(m-n)
            points.append((x, m*x + b))
    return [(x, y) for x, y in points if -limit <= x <= limit and all(
        abs(Fraction(row["local_ms"]) * (1 + Fraction(x, 10**6)) + y - row["master_ms"]) <= row["uncertainty_ms"]
        for row in rows)]


def outward(values):
    return [math.floor(min(values)), math.ceil(max(values))]


def test_correlated_error_bounds_match_independent_rational_vertices():
    rng = random.Random(903)
    for i in range(180):
        drift = rng.randint(-200, 200)
        start = rng.randint(-1000, 1000)
        instants = [0, 1_000_000, 2_000_000, rng.randint(-10**8, 10**8)]
        records = [anchor(t, start + round(t * drift / 10**6), rng.randint(1, 10)) for t in instants]
        if i % 3 == 1:
            records.append(anchor(500_000, start + 9000))
        records.append(anchor(300_000, start + round(drift * 0.3), 0 if i % 3 == 2 else 6))
        points = oracle(records, 225)
        value = rng.randint(-10**9, 10**9)
        result = media.align_timeline(records, [event(value)], max_ppm=225)
        if not points:
            assert result["gaps"] and not result["events"] and "C" not in result["streams"]
            continue
        line, = result["events"]
        model = result["streams"]["C"]
        assert model["ppm"] == outward([x for x, _ in points])
        assert model["offset_ms"] == outward([y for _, y in points])
        for name, t in (("master_start", value), ("master_end", value + 100)):
            assert line[name] == outward([t + x*Fraction(t, 10**6) + y for x, y in points])
        assert line["asr"] is True and line["diarization"] is True


@pytest.mark.parametrize("bad", [True, -1, 1.2, "1", 1_000_000])
def test_rate_ceiling_is_a_nonnegative_integer_with_positive_clock_speed(bad):
    with pytest.raises(ValueError):
        media.clock_bounds([anchor()], max_ppm=bad)


@pytest.mark.parametrize("field,value", [
    ("local_ms", True), ("master_ms", 0.0), ("uncertainty_ms", -1), ("stream", ""), ("confirmed", "yes"),
    ("support", 0), ("stream", "master"), ("local_ms", 2**80),
])
def test_invalid_calibration_cannot_establish_a_mapping(field, value):
    with pytest.raises(ValueError):
        media.clock_bounds([anchor(**{field: value})], max_ppm=250)


def test_declined_and_unsourced_anchors_remain_gaps():
    result = media.clock_bounds([anchor(0, confirmed=False), anchor(5000, support="")], max_ppm=50)
    assert not result["streams"] and len(result["gaps"]) == 2


def test_conflict_affects_only_the_corresponding_track():
    rows = [anchor(0), anchor(0, 50), anchor(100, 30, 0, stream="East")]
    result = media.align_timeline(rows, [event(stream="East"), event(), event(stream="West")], max_ppm=0)
    assert list(result["streams"]) == ["East"]
    valid, = result["events"]
    assert valid["master_start"] == [30, 30]
    assert sorted(line["stream"] for line in result["unresolved"]) == ["C", "West"]
    assert all(s in str(result["gaps"]) for s in ["C", "West"])


def test_exact_single_point_intersection_and_extrapolation():
    rows = [anchor(-2_000_000, -300, 0), anchor(2_000_000, 100, 0)]
    result = media.align_timeline(rows, [event(3_000_000, asr=False, diarization=False)], max_ppm=100)
    line, = result["events"]
    assert line["master_start"] == [3000200, 3000200] and not line["asr"]
    assert line["extrapolated"] and line["clock_support"] == [r["support"] for r in rows]


@pytest.mark.parametrize("change", [
    {"start_ms": False}, {"end_ms": -1}, {"support": ""}, {"asr": "false"}, {"kind": "unknown"},
])
def test_invalid_timeline_events_cannot_be_certified(change):
    with pytest.raises(ValueError):
        media.align_timeline([anchor()], [event(**change)], max_ppm=50)


def test_calibration_table_must_supply_its_own_rate_ceiling():
    header = b"stream,local_ms,master_ms,uncertainty_ms,max_ppm\n"
    incompatible = header + b"C,0,30,1,150\nC,1000000,130,1,150\n"
    rejected = inspect_artifact("clock.csv", incompatible, scan_required=False)
    assert rejected["gaps"] and not rejected["alignment"]["streams"]
    data = header + b"C,0,30,1,150\nC,1000000,1000130,1,150\n"
    result = inspect_artifact("clock.csv", data, scan_required=False)
    assert result["alignment"]["streams"]["C"]["ppm"] == [98, 102]
    assert result["alignment"]["max_ppm"] == 150 and not result["gaps"]
    assert result["alignment"]["anchors"][0]["sha256"] == result["sha256"]
    bad = inspect_artifact("clock.csv", data.replace(b",1000130,1,150", b",1000130,1,160"), scan_required=False)
    assert bad["gaps"] and not bad.get("alignment", {}).get("streams")

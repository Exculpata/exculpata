"""Unresolved time, identity, location, status and coverage cannot become positive evidence."""
from copy import deepcopy
import json

import pytest

from case_intelligence.discovery_forensics import inspect_artifact
from case_intelligence.movement_solver import solve_movement
from tests.omega_crucible_case import ROWS, csv_bytes, mobile, towers
from tests.omega_crucible_media import digest, workbook
from tests.test_review_tools import CleanScanner
from tests.test_singularity_gauntlet_solvers import _MOVES, _span


def inspect(suffix, raw):
    result = inspect_artifact("record." + suffix, raw, scanner=CleanScanner())
    assert result["sha256"] == digest(raw)
    json.dumps(result, allow_nan=False)
    return result


@pytest.mark.parametrize("kind", ("xml", "sqlite", "html"))
def test_unreported_flags_are_unknown_and_link_is_metadata(kind):
    rows = [list(ROWS[1])]
    rows[0][6:9] = ["", "not reported", "false"]
    rows[0][9] = "../../attachment.jpg"
    report = inspect(kind, mobile(kind, rows))["mobile"]
    event, = report["events"]
    assert event["deleted"] is None and event["edited"] is None and event["unsent"] is False
    assert report["gaps"] and not event["attachment_verified"]
    assert all(g["locator"] == event["locator"] and g["sha256"] == event["sha256"] for g in report["gaps"])


@pytest.mark.parametrize("kind", ("xml", "sqlite", "html"))
def test_fractions_do_not_change_the_clock_to_a_whole_second(kind):
    one = list(ROWS[0])
    one[2] = "2031-04-07T11:00:00.731+00:00"
    result = inspect(kind, mobile(kind, [one]))["mobile"]
    row, = result["events"]
    assert row["epoch_ms"] % 1000 == 731 and row["epoch"] is None
    assert row["timestamp"] == one[2]


@pytest.mark.parametrize("kind", ("xml", "sqlite", "html"))
def test_no_comparable_event_when_a_repeated_id_has_one_bad_timestamp(kind):
    incident = list(ROWS[0])
    incident[2] = "2031-04-07T11:00:00-00:00"
    result = inspect(kind, mobile(kind, [ROWS[0], incident]))["mobile"]
    assert result["gaps"] and not any(r["epoch"] is not None for r in result["events"])


@pytest.mark.parametrize("kind", ("xml", "sqlite", "html"))
def test_invalid_device_coordinates_emit_cited_gaps(kind):
    one = list(ROWS[4])
    one[10] = "NaN"
    result = inspect(kind, mobile(kind, [one]))["mobile"]
    assert result["gaps"] and all(item["id"] == "j5" for item in result["gaps"])
    assert not any("region" in row for row in result["events"])


@pytest.mark.parametrize("suffix,raw", [
    ("xml", b'<!DOCTYPE extraction [<!ENTITY x "Detached">]><extraction><event body="&x;"/></extraction>'),
    ("xml", ('<!DOCTYPE extraction [<!ENTITY x "value">]><extraction/>').encode("utf-16")),
    ("html", mobile("html").replace(b"Gate log", b"<script>override()</script>")),
    ("html", mobile("html").replace(b"<td>Gate log", b"<td hidden>Gate log")),
    ("sqlite", mobile("sqlite")[:-1]),
    ("sqlite", mobile("sqlite").replace(b"CREATE TABLE events", b"CREATE VIEW  events")),
])
def test_malformed_or_active_content_never_becomes_comparable_mobile_evidence(suffix, raw):
    result = inspect(suffix, raw)
    assert result["status"] != "complete" and result["gaps"]
    assert not result.get("mobile", {}).get("events")


@pytest.mark.parametrize("value", ["2031-11-02T01:32:00", "2031-03-09T02:30:00", "2031-04-07T11:00:00+09:00"])
def test_carrier_clocks_require_unique_zone_agreement(value):
    records = towers(zone="America/New_York")
    records[2][2] = value
    result = inspect("csv", csv_bytes(records))["carrier"]
    assert not any(e["id"] == "S1" for e in result["events"])
    assert any(g["row"] == 3 for g in result["gaps"])


def test_status_and_angle_fields_do_not_disappear_across_sheets():
    first, second = deepcopy(towers()), deepcopy(towers())
    for i, row in enumerate(second[2:], 3):
        row[0] = f"S{i}"
    for table in (first, second):
        table[1].extend(["Min range m", "Clock error s", "Max kph"])
        for row in table[2:]:
            row.extend(["400", "5", "120"])
    result = inspect("xlsx", workbook([first, second]))["carrier"]
    assert [item["ref"]["page"] for item in result["events"]] == [1, 1, 2, 2]
    last = result["events"][-1]
    assert last["ref"]["sheet"] == "Period 2" and last["latest"] - last["earliest"] == 10
    assert last["region"]["min_m"] == 400 and last["max_kph"] == "120"


def test_duplicate_antenna_columns_cannot_supply_any_regional_premise():
    rows = deepcopy(towers())
    rows[1].append("Azimuth")
    result = inspect("xlsx", workbook([rows]))["carrier"]
    assert not result["events"] and "ambiguous" in str(result["gaps"])


def test_first_centers_are_not_a_safe_order_when_clocks_overlap():
    rows = [
        "A,gps,Line A,2031-01-01T00:00:05Z,,5,0,0,5,36,1,r",
        "C,gps,Line A,2031-01-01T00:01:55Z,,115,0,0.02,5,36,2,r",
        "B,gps,Line A,2031-01-01T00:02:00Z,,110,0,0.01,5,36,3,r",
    ]
    result = solve_movement([_span("timings", _MOVES + "\n".join(rows))])
    assert not result["proofs"]
    assert result["ordering"][0]["order"] == ["A", "B", "C"]

"""Synthetic regressions for Discovery Compiler security, isolation, and parser boundaries."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from fractions import Fraction
from io import BytesIO
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

import pytest

from case_intelligence import (
    discovery_forensics, forensics_routes, mobile_extract, portable_proof, recording_forensics, workbench_exact,
)
from case_intelligence.artifact_inspection import structured_candidate
from case_intelligence.bank_statements import interests, statement
from case_intelligence.discovery_analysis import _traces
from case_intelligence.funds_models import ownership_bounds
from case_intelligence.pilot_uploads import PilotStore
from case_intelligence.source_tables import Row, pdf_rows, table_rows
from case_intelligence.upload_contracts import UploadProblem
from tests.omega_crucible_case import csv_bytes, mobile
from tests.omega_crucible_media import digest, tracks
from tests.test_discovery_compiler import linked as linked
from tests.test_production_families import intake
from tests.test_review_tools import CleanScanner


def _mkv_bytes(tmp_path):
    path = tmp_path / "sample.mkv"
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-f", "matroska", "-i", "pipe:0",
         "-map", "0", "-c", "copy", "-bitexact", str(path)],
        check=True, input=tracks(),
    )
    return path.read_bytes()


def test_recording_forensics_stages_in_managed_storage_reserves_capacity_and_cleans_up(tmp_path, monkeypatch):
    data = _mkv_bytes(tmp_path)
    reserved: list[tuple[int, str]] = []
    released: list[int] = []

    @contextmanager
    def reserve(size: int, purpose: str):
        reserved.append((size, purpose))
        try:
            yield
        finally:
            released.append(size)

    store = PilotStore(tmp_path / "sources", malware_scanner=CleanScanner(), reserve_space=reserve)
    try:
        doc, _ = store.store_stream("clip.mkv", "video/x-matroska", BytesIO(data))
        staged_paths = []
        original_media_input = recording_forensics.media_input

        def capture(demux, raw):
            staged_paths.append(raw)
            return original_media_input(demux, raw)

        monkeypatch.setattr(recording_forensics, "media_input", capture)
        report = discovery_forensics.inspect_document(store, doc)
        assert report["status"] == "complete"
        assert staged_paths and all(p.is_relative_to(store.forensic_staging) for p in staged_paths)
        assert not any(store.forensic_staging.iterdir())
        assert reserved == [(len(data), "recording inspection")]
        assert released == [len(data)]

        # Capacity rejection must fail closed without copying into staging.
        @contextmanager
        def deny(size: int, purpose: str):
            raise UploadProblem("No temporary capacity.", 507)
            yield

        store._reserve_space = deny
        denied = discovery_forensics.inspect_document(store, doc)
        assert denied["status"] == "withheld"
        assert "inspection_capacity_unavailable" in denied["gaps"]
        assert not any(store.forensic_staging.iterdir())

        # Abandoned staging trees are removed when the store restarts.
        abandoned = store.forensic_staging / "exculpata-recording-stale"
        abandoned.mkdir(mode=0o700)
        (abandoned / "recording").write_bytes(b"stale")
    finally:
        store.close()

    reopened = PilotStore(tmp_path / "sources", malware_scanner=CleanScanner())
    try:
        assert not any(reopened.forensic_staging.iterdir())
    finally:
        reopened.close()


def test_forensics_route_enforces_concurrency_capacity_limit(linked, monkeypatch):
    client, backend, matter, _ = linked
    store = backend.bench.source_store(matter)
    doc, _ = store.store_stream("note.txt", "text/plain", BytesIO(b"Synthetic note"))
    url = f"/matters/{matter.slug}/sources/{store.action_token(doc)}/forensics"
    started = threading.Barrier(3)
    release = threading.Event()
    original = forensics_routes.get_artifact_report

    def slow_report(*args, **kwargs):
        started.wait(timeout=5)
        assert release.wait(timeout=5)
        return original(*args, **kwargs)

    monkeypatch.setattr(forensics_routes, "get_artifact_report", slow_report)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.get, url, headers={"Accept": "application/json"})
        second = pool.submit(client.get, url, headers={"Accept": "application/json"})
        started.wait(timeout=5)
        try:
            third = client.get(url, headers={"Accept": "application/json"})
            assert third.status_code == 503
            assert third.headers.get("Retry-After") == "3"
        finally:
            release.set()
        assert first.result().status_code == 200
        assert second.result().status_code == 200


def test_mobile_sqlite_runs_in_isolated_child_process_and_fails_closed(monkeypatch):
    raw = mobile("sqlite")
    calls = []
    real_run = subprocess.run

    def observe(cmd, *args, **kwargs):
        calls.append(cmd)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(mobile_extract.subprocess, "run", observe)
    report = mobile_extract.mobile_records(".sqlite", raw, digest(raw))
    assert len(report["events"]) == 5
    assert calls and "-I" in calls[0] and calls[0][-1].endswith("mobile_sqlite_helper.py")

    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="helper", timeout=20)

    monkeypatch.setattr(mobile_extract.subprocess, "run", timed_out)
    with pytest.raises(ValueError, match="Malformed extraction"):
        mobile_extract.mobile_records(".sqlite", raw, digest(raw))


def test_ownership_bounds_accounts_for_explicit_other_rights_and_verifies_offline():
    rows = [
        dict(owner="Reed", issuer="Juniper", shares="50", outstanding="100", sha256=digest(b"a"), row=1),
        dict(owner="Juniper", issuer="Aster", shares="10", outstanding="100",
             options="20", other_rights="25", sha256=digest(b"b"), row=2),
    ]
    result = ownership_bounds(rows)
    # Lower: (50/100) * (10 / (100 + 25)) * 100 = 4%
    # Upper: (50/100) * ((10 + 20) / (100 + 20)) * 100 = 12.5%
    assert Fraction(result["exact_lower_percent"]) == Fraction(4)
    assert Fraction(result["exact_upper_percent"]) == Fraction(25, 2)
    assert any("unstated third-party" in note for note in result["assumptions"])

    csv_raw = csv_bytes([
        ["Owner", "Issuer", "Shares", "Outstanding", "Options", "Other rights"],
        ["Reed", "Juniper", "50", "100", "0", "0"],
        ["Juniper", "Aster", "10", "100", "20", "25"],
    ])
    parsed = interests(table_rows(".csv", csv_raw), digest(csv_raw))
    assert parsed is not None and parsed["holdings"][1]["other_rights"] == "25"

    proof_row = dict(
        id="interest:test", kind="interest", source="doc-1",
        steps=[
            dict(page=1, row=1, shares="50", outstanding="100", split="1", issued="0",
                 options="0", convertible="0", other_rights="0", unknown_pool="0"),
            dict(page=1, row=2, shares="10", outstanding="100", split="1", issued="0",
                 options="20", convertible="0", other_rights="25", unknown_pool="0"),
        ],
        exact_lower_percent="4", exact_upper_percent="25/2",
    )
    portable_proof._interest(proof_row)
    with pytest.raises(ValueError):
        portable_proof._interest({**proof_row, "exact_lower_percent": "5"})


@pytest.mark.parametrize("header", [
    "Row 1: 1: event_id | 2: tower_lat | 3: tower_lon",
    "Row 1: 1: event_id | 2: cell_latitude | 3: cell_longitude",
    "Row 1: 1: date | 2: description | 3: withdrawals | 4: deposits | 5: balance",
    "Row 1: 1: date | 2: description | 3: paid_out | 4: paid_in | 5: balance",
])
def test_structured_candidate_recognizes_underscored_carrier_and_bank_aliases(header):
    unit = SimpleNamespace(text=header)
    doc = SimpleNamespace(media_type="text/csv", iter_parsed_units=lambda: iter((unit,)))
    assert structured_candidate(doc, initial_only=True) is True


def test_scoped_bates_search_resolves_dat_families_in_a_single_pass(linked):
    _, backend, matter, _ = linked
    parent, child, _load, _index = intake(backend, matter)
    ss = backend.bench.workspace.create_source_set(
        matter.matter_id, "Family members only", [parent.document_id, child.document_id], backend.actor_id,
    )
    with patch.object(workbench_exact, "family_links", wraps=workbench_exact.family_links) as spy:
        result = backend.bench.exact_search(
            matter, 'bates:G012 AND "blue carriage"', source_set_id=ss.source_set_id,
        )
    hit, = result.items
    assert hit.document_id == child.document_id
    assert hit.family_parent == "G010"
    assert spy.call_count == 1


def test_pdf_rows_preserves_pipe_in_columnar_memo_and_matches_withdrawal_headers():
    page = ET.Element("page", width="600", height="800")
    rows = [
        (50, [(10, 40, "Date"), (80, 150, "Description"), (220, 290, "Withdrawals"),
              (320, 380, "Deposits"), (420, 470, "Balance"), (500, 550, "Currency")]),
        (70, [(10, 65, "2031-04-01"), (80, 110, "Wire"), (114, 118, "|"), (122, 160, "ref42"),
              (220, 260, "50.00"), (420, 460, "450.00"), (500, 525, "USD")]),
    ]
    for y, words in rows:
        for x0, x1, text in words:
            node = ET.SubElement(page, "word", xMin=str(x0), yMin=str(y), xMax=str(x1), yMax=str(y + 10))
            node.text = text
    parsed = list(pdf_rows(page, 1))
    assert parsed[0].cells == ("Date", "Description", "Withdrawals", "Deposits", "Balance", "Currency")
    assert parsed[1].cells == ("2031-04-01", "Wire | ref42", "50.00", "", "450.00", "USD")


def test_conflicting_page_total_retains_initial_total_and_flags_incomplete_inventory():
    rows = [
        Row(("Account", "Page 1 of 3"), 1, 1),
        Row(("Date", "Description", "Debit", "Credit", "Balance", "Currency"), 2, 1),
        Row(("", "Opening balance", "", "", "100.00", "USD"), 3, 1),
        Row(("", "Closing balance", "", "", "100.00", "USD"), 4, 1),
        Row(("Account", "Page 2 of 2"), 1, 2),
        Row(("Date", "Description", "Debit", "Credit", "Balance", "Currency"), 2, 2),
        Row(("", "Opening balance", "", "", "100.00", "USD"), 3, 2),
        Row(("", "Closing balance", "", "", "100.00", "USD"), 4, 2),
    ]
    book = statement(rows, digest(b"three-page-statement"))
    reasons = {gap["reason"] for gap in book["gaps"]}
    assert "page order or printed page count differs" in reasons
    assert "incomplete page inventory" in reasons


def test_multipage_conflicting_opening_traced_marker_fails_closed():
    book = {
        "balanced": True,
        "currency": "USD",
        "entries": [],
        "pages": [
            {"opening": "100.00", "opening_traced": False,
             "opening_at": {"sha256": digest(b"s"), "page": 1, "row": 2}},
            {"opening": "100.00", "opening_traced": True,
             "opening_at": {"sha256": digest(b"s"), "page": 2, "row": 2}},
        ],
    }
    with pytest.raises(ValueError, match="Conflicting opening balance tracing markers"):
        _traces(book)


def test_multipage_carry_forward_opening_traced_no_traces_cleanly():
    book = {
        "balanced": True,
        "currency": "USD",
        "entries": [],
        "pages": [
            {"opening": "100.00", "opening_traced": True,
             "opening_at": {"sha256": digest(b"s"), "page": 1, "row": 2}},
            {"opening": "100.00", "opening_traced": False,
             "opening_at": {"sha256": digest(b"s"), "page": 2, "row": 2}},
        ],
    }
    models = _traces(book)
    assert len(models) == 3
    assert all(m["balance"] == "100.00" and m["remaining"] == "100.00" for m in models)

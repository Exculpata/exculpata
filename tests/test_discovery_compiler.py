"""One authorized route through original inspection, solver inputs and reviewer endpoints."""
from copy import deepcopy
from decimal import Decimal
from io import BytesIO

import pytest

from case_intelligence.case_assistant_tools import AssistantAccessError, MatterToolRuntime
from case_intelligence.source_roles import SourceRoleService
from tests.omega_crucible_case import PAGES, bank, csv_bytes
from tests.test_review_tools import CleanScanner
from tests.test_trial_review import linked as linked

MIME = {
    "csv": "text/csv", "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def admit(backend, matter, name, raw, *, role="discovery_production", media_type=None):
    store = backend.bench.source_store(matter)
    store.malware_scanner = CleanScanner()
    doc, _ = store.store_stream(name, media_type or MIME[name.rsplit(".", 1)[1]], BytesIO(raw))
    backend.bench._ensure_source_organizations(matter, store)
    SourceRoleService(backend.bench.workspace).update(
        matter.matter_id, backend.actor_id, store.action_token(doc), source_role=role,
        expected_revision=0, request_id="designate-original",
    )
    return doc


def tagged(*, flags=True):
    headers = ["Date", "Description", "Amount", "Balance", "Currency"]
    rows = [headers,
            ["", "Opening balance", "", "100", "USD"],
            ["2031-01-02", "receipt", "60", "160", "USD"],
            ["2031-01-03", "draft", "-120", "40", "USD"],
            ["2031-01-04", "refund", "50", "90", "USD"],
            ["2031-01-05", "fee", "-20", "70", "USD"],
            ["", "Closing balance", "", "70", "USD"]]
    if flags:
        for row, flag in zip(rows, ("Traced", "no", "yes", "no", "no", "no", ""), strict=True):
            row.append(flag)
    return csv_bytes(rows)


@pytest.mark.parametrize("kind", ["csv", "xlsx", "pdf"])
def test_all_statements_are_available_to_compiler_and_assistant(linked, kind):
    client, backend, matter, _ = linked
    doc = admit(backend, matter, f"account.{kind}", bank(kind))
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend,
                                allowed_document_ids=frozenset([doc.document_id]))
    report = runtime.invoke("inspect_artifact", {"document_id": doc.document_id})
    assert report["statement"]["balanced"]
    assert report["sha256"] == doc.digest and report["source_version_id"] == doc.version_id
    result = runtime.invoke("reconcile_flows", {"document_ids": [doc.document_id]})
    ledger, = result["statements"]
    assert ledger["sha256"] == doc.digest and ledger["closing"] == "50.00"
    assert ledger["document_id"] == doc.document_id and ledger["source_version_id"] == doc.version_id
    assert ledger["balanced"] and len(ledger["entries"]) == 4
    assert not result["traces"]
    data = client.get(f"/matters/{matter.slug}/dossier", headers={"Accept": "application/json"}).json()
    assert data["flows"]["statements"][0]["sha256"] == doc.digest
    assert any(row["sha256"] == doc.digest and "balance" in row["fact"].lower()
               for row in data["candidates"])
    assert {ref.document_id for ref in runtime.inspected_refs} == {doc.document_id}


def test_fund_traces_require_explicit_markings_and_current_discovery_role(linked):
    _, backend, matter, _ = linked
    doc = admit(backend, matter, "tagged.csv", tagged())
    store = backend.bench.source_store(matter)
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    options = {"document_ids": [doc.document_id]}
    result = runtime.invoke("reconcile_flows", options)
    assert {x["model"]: Decimal(x["remaining"]) for x in result["traces"]} == {"LIBR": 40, "FIFO": 20, "LIFO": 0}
    assert all(step["sha256"] == doc.digest for model in result["traces"] for step in model["steps"])
    SourceRoleService(backend.bench.workspace).update(
        matter.matter_id, backend.actor_id, store.action_token(doc), source_role="defense_background",
        expected_revision=1, request_id="reclassify",
    )
    with pytest.raises(AssistantAccessError):
        runtime.invoke("reconcile_flows", options)


def test_cited_break_reaches_assistant_and_blocks_tracing(linked):
    _, backend, matter, _ = linked
    pages = deepcopy(PAGES)
    pages[0][3][4] = "1350.02"
    doc = admit(backend, matter, "inconsistent.xlsx", bank("xlsx", pages))
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    result = runtime.invoke("reconcile_flows", {"document_ids": [doc.document_id]})
    assert not result["statements"][0]["balanced"] and not result["traces"]
    assert any("accounting_discontinuity" in gap and doc.document_id in gap for gap in result["gaps"])


def test_ownership_uses_approved_rows_not_model_arithmetic(linked):
    _, backend, matter, _ = linked
    records = [["Owner", "Issuer", "Shares", "Outstanding", "Options", "Convertible", "Issued", "Split"],
               ["Reed", "Juniper", "50", "100", "0", "0", "0", "1"],
               ["Juniper", "Aster", "10", "100", "10", "10", "0", "1"]]
    doc = admit(backend, matter, "interests.csv", csv_bytes(records))
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    result = runtime.invoke("reconcile_flows", {"document_ids": [doc.document_id]})
    report, = result["ownership_bounds"]
    assert Decimal(report["lower_percent"]) == 5 and Decimal(report["upper_percent"]) == Decimal("12.5")
    assert all(row["sha256"] == doc.digest for row in report["sources"])
    assert [row["row"] for row in report["sources"]] == [2, 3]


@pytest.mark.parametrize("suffix,mime", [
    ("xml", "application/xml"), ("html", "text/html"), ("sqlite", "application/vnd.sqlite3"),
])
def test_mobile_extraction_replays_from_original_without_inline_markup(linked, suffix, mime):
    from case_intelligence.proof_extraction import iter_native_units
    from tests.omega_crucible_case import mobile

    client, backend, matter, _ = linked
    raw = mobile(suffix)
    doc = admit(backend, matter, f"phone.{suffix}", raw, media_type=mime)
    store = backend.bench.source_store(matter)
    path = f"/matters/{matter.slug}/sources/{store.action_token(doc)}"
    assert client.get(path + "/content").status_code == 404
    assert client.head(path + "/content").status_code == 404
    report = client.get(path + "/forensics", headers={"Accept": "application/json"}).json()
    assert report["mobile"]["events"][1]["edited"]
    result = backend.bench.exact_search(matter, '"Gate log"')
    assert result.total == 1 and result.items[0].document_id == doc.document_id
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    motion = runtime.invoke("solve_movement", {"document_ids": [doc.document_id]})
    assert {r["event_id"] for r in motion["events"]} == {"j1", "j2", "j4", "j5"}
    assert {r["event_id"] for r in motion["unresolved"]} == {"j3"}
    assert all(event["ref"]["sha256"] == doc.digest for event in motion["events"])
    assert not motion["proofs"] and all(event.get("subject") != "Finch" for event in motion["events"])
    units = list(doc.iter_parsed_units())
    evidence = dict(source_name=doc.display_name, media_type=doc.media_type, original_sha256=doc.digest,
                    units=len(units), page_count=doc.page_count)
    assert list(iter_native_units(evidence, raw)) == [(u.number, u.text) for u in units]


@pytest.mark.parametrize("explicit", (True, False))
def test_carrier_uses_only_recorded_premises_and_exposes_bounds_to_counsel(linked, explicit):
    from tests.omega_crucible_case import towers

    client, backend, matter, _ = linked
    rows = deepcopy(towers())
    if explicit:
        rows[1].extend(["Clock error s", "Max kph"])
        for row in rows[2:]:
            row.extend(["3", "150"])
    doc = admit(backend, matter, "carrier.csv", csv_bytes(rows))
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    motion = runtime.invoke("solve_movement", {"document_ids": [doc.document_id]})
    assert [r["event_id"] for r in motion["events"]] == ["S1", "S2"]
    assert all("region" in r and "lat" not in r for r in motion["events"])
    if explicit:
        proof, = motion["proofs"]
        assert proof["event_ids"] == ["S1", "S2"] and int(proof["extra_seconds"]) > 10000
        assert all(r["document_id"] == doc.document_id and r["sha256"] == doc.digest
                   for edge in proof["constraints"] for r in edge["refs"])
        data = client.get(f"/matters/{matter.slug}/dossier", headers={"Accept": "application/json"}).json()
        assert any(row["section"] == "Travel bounds" and row["sha256"] == doc.digest for row in data["candidates"])
    else:
        assert not motion["proofs"] and motion["gaps"]
        assert "speed" in str(motion["gaps"]).casefold()

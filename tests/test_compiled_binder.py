"""Compile tagged originals through the live Assistant, binder and independent verifier."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

from case_intelligence import portable_proof as proof
from case_intelligence.case_assistant import CaseAssistant
from case_intelligence.case_assistant_tools import MatterToolRuntime
from case_intelligence.courtroom_disclosure import calibration_records
from case_intelligence.recording_forensics import table_alignment
from case_intelligence.upload_contracts import ARCHIVE_MEDIA_TYPES, DOCUMENT_MEDIA_TYPES
from tests import omega_crucible_media as media
from tests.omega_crucible_case import bank, csv_bytes, mobile, towers
from tests.test_discovery_compiler import admit, linked as linked, tagged
from tests.test_evidence_timeline import packet
from tests.test_production_families import intake


def export(linked, tmp_path):
    client, _, matter, _ = linked
    response = client.get(f"/matters/{matter.slug}/courtroom-binder")
    assert response.status_code == 200, response.content[:200]
    root = response.headers["X-Exculpata-Root-SHA256"]
    bundle = proof.verify_zip(response.content, expected_root=root)
    path = tmp_path / "counsel.zip"
    path.write_bytes(response.content)
    verifier = Path(__file__).resolve().parents[1] / "tools" / "verify_exculpata_proof.py"
    subprocess.run([sys.executable, "-I", "-S", verifier, path, "--root", root], check=True, timeout=30)
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert "Compiled discovery" in archive.read("index.html").decode()
        assert "Compiled discovery" not in archive.read("jury.html").decode()
        review = json.loads(archive.read("review/discovery.json"))
        assert manifest["solver_gaps"] == review["gaps"]
        originals = {r["id"]: archive.read(r["path"]) for r in bundle["records"] if r["kind"] == "original"}
    assert "Private hypothesis" not in json.dumps(review)
    return review, bundle, originals


def opened(bundle, originals, row):
    selected = proof.disclose_evidence(bundle, [row["id"]])
    assert proof.verify_disclosure(selected, originals, expected_root=bundle["root_sha256"])
    assert not any(r["kind"] == "private" for r in selected["records"])
    assert "review/discovery.json" not in json.dumps(selected)
    return selected


def test_distinct_offsets_at_distinct_clock_rates_require_affine_replay():
    raw = b"stream,local_ms,master_ms,uncertainty_ms,max_ppm\ncam,0,20,0,500\ncam,100000,100050,0,500\n"
    report = dict(alignment=table_alignment(".csv", raw, sha256(raw).hexdigest()))
    record, = calibration_records("table", report)
    assert record["kind"] == "affine" and record["max_ppm"] == 500
    original = dict(id="table", kind="original", path="originals/table.csv", sha256=sha256(raw).hexdigest(),
                    version="current", media_type="text/csv")
    tree = proof.merkle_evidence([original, record])
    opened(tree, {"table": raw}, record)
    for change in (dict(offsets=[20, 21]), dict(max_ppm=20), dict(exact_ppm=["299", "300"])):
        with pytest.raises(ValueError):
            proof.merkle_evidence([original, {**record, **change}])


def test_compiled_arithmetic_replays_independently_and_respects_opening_scope(linked, tmp_path):
    _, backend, matter, _ = linked
    doc = admit(backend, matter, "marked.csv", tagged())
    books = [admit(backend, matter, f"book.{ext}", bank(ext)) for ext in ("pdf", "xlsx")]
    holdings = [["Owner", "Issuer", "Shares", "Outstanding", "Options", "Convertible", "Issued", "Split"],
                ["Reed", "Juniper", "50", "100", "0", "0", "0", "1"],
                ["Juniper", "Aster", "10", "100", "10", "10", "0", "1"]]
    equity = admit(backend, matter, "interests.csv", csv_bytes(holdings))
    step = CaseAssistant.review_step(MatterToolRuntime(matter.matter_id, backend.actor_id, backend),
                                     "reconcile_flows", {"document_ids": [doc.document_id]})
    assert step["observations"]["traces"] == 3
    review, tree, originals = export(linked, tmp_path)
    assert {r["sha256"] for r in review["flows"]["statements"]} == {d.digest for d in [doc, *books]}
    assert review["flows"]["ownership_bounds"][0]["exact_upper_percent"] == "25/2"
    rows = tree["records"]
    traces = [r for r in rows if r["kind"] == "trace"]
    assert {r["model"]: int(r["remaining"].split(".")[0]) for r in traces} == {"FIFO": 20, "LIFO": 0, "LIBR": 40}
    positions, = [r for r in rows if r["kind"] == "interest"]
    balances = [r for r in rows if r.get("operation") == "running_balance"]
    assert {r["inputs"][-1]["id"] for r in balances} == {d.document_id for d in [doc, *books]}
    for row in [*traces, positions, *balances]:
        items = opened(tree, originals, row)["records"]
        source, = [r for r in items if r["kind"] == "original"]
        assert source["id"] == (equity.document_id if row is positions else row.get("source", source["id"]))
        if row in traces:
            assert source["id"] == doc.document_id
        changed = deepcopy(row)
        key = {"trace": "remaining", "interest": "exact_upper_percent", "calculation": "result"}[row["kind"]]
        changed[key] = "7000"
        with pytest.raises(ValueError):
            proof.merkle_evidence([changed if i["id"] == row["id"] else i for i in items])


def test_multimodal_travel_proof_and_cited_clocks_are_both_preserved(linked, tmp_path):
    _, backend, matter, _ = linked
    devices = [admit(backend, matter, f"events.{suffix}", mobile(suffix), media_type=mime) for suffix, mime in (
        ("xml", "application/xml"), ("html", "text/html"), ("sqlite", "application/vnd.sqlite3"),
    )]
    rows = deepcopy(towers())
    rows[1].extend(["Clock error s", "Max kph"])
    for row in rows[2:]:
        row.extend(["3", "150"])
    carrier = admit(backend, matter, "carrier.csv", csv_bytes(rows))
    audio, clocks, narrative = packet(linked)
    review, tree, originals = export(linked, tmp_path)
    movement = review["movement"]
    assert {event["ref"]["sha256"] for event in movement["events"]} == {d.digest for d in [*devices, carrier]}
    assert all("lat" not in event for event in movement["events"] if event["event_id"] in ("S1", "S2"))
    timeline = movement["timeline"]
    assert [r["sha256"] for r in timeline["events"]] == [audio.digest] * 2 + [narrative.digest] * 2
    assert timeline["events"][0]["master_start"] == [2299, 2302]
    for kind, doc in (("affine", clocks), ("unsat", carrier)):
        row, = [r for r in tree["records"] if r["kind"] == kind]
        items = opened(tree, originals, row)["records"]
        source, = [r for r in items if r["kind"] == "original"]
        assert source["sha256"] == doc.digest


def test_private_review_reports_layers_revisions_families_and_archive_occurrences_without_text(linked, tmp_path):
    _, backend, matter, _ = linked
    sources = {
        "edits.docx": media.word(), "brief.pptx": media.slides(), "scan.tiff": media.stack(3),
        "box.zip": media.zip64("gate.txt", b"cart"), "set.tar.gz": media.tar(".gz"),
        "set.tar.bz2": media.tar(".bz2"), "mail.mbox": media.mailbox(),
        "changes.pdf": media.document([["masked phrase"]], previous=media.document([["earlier version"]]), cover=1),
    }
    types = {**DOCUMENT_MEDIA_TYPES, **ARCHIVE_MEDIA_TYPES}
    docs = {name: admit(backend, matter, name, raw, media_type=types[Path(name).suffix]) for name, raw in sources.items()}
    _, _, dat, index = intake(backend, matter)
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    for doc in docs.values():
        assert runtime.invoke("inspect_artifact", {"document_id": doc.document_id})["sha256"] == doc.digest
    review, tree, _ = export(linked, tmp_path)
    assert all(doc.digest in {r.get("sha256") for r in tree["records"]} for doc in docs.values())
    family, = review["families"]
    assert family["dat_sha256"] == dat.digest and family["index_sha256"] == index.digest
    by_name = {name: next(item for item in review["inspections"] if item["sha256"] == doc.digest)
               for name, doc in docs.items()}
    assert by_name["scan.tiff"]["coverage"]["inspected_pages"] == 3
    for name in ("box.zip", "set.tar.gz", "set.tar.bz2", "mail.mbox"):
        assert by_name[name]["children"] and by_name[name]["children"][0]["occurrence"]
    assert len(by_name["changes.pdf"]["revisions"]) == 2
    assert "obscured_text" in {item["kind"] for item in by_name["changes.pdf"]["findings"]}
    for name in ("edits.docx", "brief.pptx"):
        assert any(item["layer"] != "body" and item["locator"] for item in by_name[name]["layers"])
    for phrase in ("hidden note", "Check hue", "Check timing", "masked phrase", "earlier version"):
        assert phrase not in json.dumps(review)

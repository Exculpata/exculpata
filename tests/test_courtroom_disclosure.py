"""Real software and synthetic artifacts exercise both sides of the disclosure boundary."""
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from case_intelligence.portable_proof import (
    disclose_evidence, merkle_evidence, verify_directory, verify_disclosure,
)
from case_intelligence.proof_bundle import verify_proof_bundle
from case_intelligence.source_roles import SourceRoleService
from tests.singularity_case import productions
from tests.test_review_tools import CleanScanner
from tests.test_singularity_gauntlet_courtroom import _items
from tests.test_trial_review import linked as linked


def test_standalone_verifier_has_no_package_dependency():
    script = Path("tools/verify_exculpata_proof.py")
    assert script.read_bytes() == Path("src/case_intelligence/portable_proof.py").read_bytes()
    assert subprocess.run([sys.executable, "-I", "-S", str(script), "--help"], timeout=5).returncode == 0


def test_full_and_opened_arithmetic_cannot_rebind_or_use_missing_trust_anchor():
    proof = merkle_evidence(_items())
    root = proof["root_sha256"]
    files = {"gate": b"42", "wire": b"19"}
    part = disclose_evidence(proof, ["loss"])
    assert verify_proof_bundle(part, files, expected_root=root)
    assert not verify_proof_bundle(part, files)
    assert not verify_proof_bundle(part, files, expected_root=root, inventory=[])
    for record in part["records"]:
        if record["id"] == "net":
            record["inputs"][0]["value"] = "43"
    assert not verify_disclosure(part, files, expected_root=root)


def test_time_receipt_crosses_dst_without_trusting_wall_order():
    row = {"kind": "calculation", "id": "clock", "operation": "seconds_between", "precision": 6,
           "inputs": [{"id": "gate", "value": "2025-11-02T01:55:00-04:00"},
                      {"id": "wire", "value": "2025-11-02T01:05:00-05:00"}], "result": "600"}
    proof = merkle_evidence([*_items(), row])
    opened = disclose_evidence(proof, ["clock"])
    assert verify_disclosure(opened, {"gate": b"42", "wire": b"19"}, expected_root=proof["root_sha256"])
    with pytest.raises(ValueError):
        merkle_evidence([*_items(), {**row, "result": "-3000"}])


def test_originals_only_export_rejects_private_source_and_preserves_review_boundaries(linked, tmp_path):
    client, backend, matter, citations = linked
    charge, call, statement, background = citations
    endpoint = f"/matters/{matter.slug}/courtroom-binder"
    for selection in (charge.document_id, background.document_id, "binder", "", "missing"):
        response = client.get(endpoint, params={"disclose": selection})
        assert response.status_code in (409, 422) and not response.content.startswith(b"PK")
    response = client.get(endpoint)
    assert response.status_code == 200, response.text[:100]
    root = response.headers["X-Exculpata-Root-SHA256"]
    folder = tmp_path / "private"
    with zipfile.ZipFile(io.BytesIO(response.content)) as package:
        package.extractall(folder)
    proof = verify_directory(folder, expected_root=root)
    chapters = json.loads((folder / "manifest.json").read_text())["chapters"]
    assert chapters[0]["questions"][0]["anchor"]["document_id"] == statement.document_id
    assert {r["id"] for r in proof["records"] if r["kind"] == "original"} == {
        statement.document_id, call.document_id}
    assert any(r["kind"] == "frame" and r["bbox"] for r in proof["records"])
    selected = tmp_path / "selected.zip"
    command = [sys.executable, "-I", "-S", "tools/verify_exculpata_proof.py", str(folder),
               "--root", root, "--select", statement.document_id, "--output", str(selected)]
    assert subprocess.run(command, timeout=15).returncode == 0
    with zipfile.ZipFile(selected) as package:
        package.extractall(tmp_path / "opened")
        for name in package.namelist():
            payload = package.read(name)
            assert all(value not in payload for value in (
                background.document_id.encode(), b"Private hypothesis", b"charge.txt",
                b"call.txt", b"work-product/", call.document_id.encode(), b"Observer"))
    assert verify_directory(tmp_path / "opened", expected_root=root)["schema"] == "exculpata.proof.v2"


def test_tagged_tables_supply_openable_unsat_and_ownership_receipts(linked, tmp_path, monkeypatch):
    client, backend, matter, _ = linked
    bench = backend.bench
    store = bench.source_store(matter)
    monkeypatch.setattr(store, "malware_scanner", CleanScanner())
    _, first, second, _ = productions(multimedia=False)
    docs = {}
    for part, name in ((first, "positions.csv"), (second, "movement.csv")):
        doc, _ = store.store_stream(name, "text/csv", io.BytesIO(part[name]))
        bench._ensure_source_organizations(matter, store)
        bench.index_document(matter, doc.document_id)
        SourceRoleService(bench.workspace).update(
            matter.matter_id, backend.actor_id, store.action_token(doc), source_role="discovery_production",
            expected_revision=0, request_id="synthetic-roles",
        )
        docs[doc.document_id] = part[name]
    response = client.get(f"/matters/{matter.slug}/courtroom-binder")
    assert response.status_code == 200, response.text[:100]
    root = response.headers["X-Exculpata-Root-SHA256"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as package:
        package.extractall(tmp_path / "private")
    proof = verify_directory(tmp_path / "private", expected_root=root)
    for kind in ("calculation", "unsat"):
        rows = [r for r in proof["records"] if r["kind"] == kind]
        assert rows
        opened = disclose_evidence(proof, [rows[-1]["id"]])
        assert verify_disclosure(opened, docs, expected_root=root)
        original, = [r for r in opened["records"] if r["kind"] == "original"]
        assert not verify_disclosure(opened, {original["id"]: b"altered"}, expected_root=root)


def test_opened_label_hole_replays_only_the_two_bounds():
    from case_intelligence.courtroom_disclosure import gap_records

    a, b, *_ = _items()
    delta = {"remaining": [["CH0004", "CH0005"]], "occurrences": [
        {"document_id": row["id"], "label": label, "basis": "filename candidate", "load_sha256": ""}
        for row, label in ((a, "CH0003"), (b, "CH0006"))]}
    gap, = gap_records(delta)
    proof = merkle_evidence([*_items(), gap])
    opened = disclose_evidence(proof, [gap["id"]])
    assert len(opened["records"]) == 3
    assert verify_disclosure(opened, {"gate": b"42", "wire": b"19"}, expected_root=proof["root_sha256"])
    with pytest.raises(ValueError):
        merkle_evidence([*_items(), {**gap, "last": "CH0007"}])


def test_opened_stream_offsets_replay_all_cited_anchors():
    from case_intelligence.courtroom_disclosure import calibration_records

    report = {"alignment": {"offsets": {"camera": [5, 8]}, "anchors": [
        dict(stream="camera", master_ms=17, local_ms=10, uncertainty_ms=2, support="Row 2"),
        dict(stream="camera", master_ms=26, local_ms=20, uncertainty_ms=2, support="Row 3")
    ]}}
    row, = calibration_records("gate", report)
    data = merkle_evidence([*_items(), row])
    assert verify_disclosure(disclose_evidence(data, [row["id"]]), {"gate": b"42"},
                             expected_root=data["root_sha256"])
    with pytest.raises(ValueError):
        merkle_evidence([*_items(), {**row, "offsets": [5, 9]}])

"""Synthetic courtroom challenges. A root always comes from separate custody."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from tests.test_saved_answer_report_support import cedar  # noqa: F401


def _api():
    from case_intelligence import proof_bundle

    return proof_bundle


def _source(key, data):
    return {"kind": "original", "id": key, "sha256": hashlib.sha256(data).hexdigest(),
            "version": "v1", "path": f"originals/{key}.txt", "media_type": "text/plain"}


def _items():
    return [_source("gate", b"42"), _source("wire", b"19"),
            _source("undisclosed", b"never send this file"),
            {"kind": "calculation", "id": "net", "operation": "subtract",
             "inputs": [{"id": "gate", "value": "42"}, {"id": "wire", "value": "19"}],
             "result": "23", "precision": -1},
            {"kind": "calculation", "id": "loss", "operation": "negate",
             "inputs": [{"id": "net", "value": "23"}], "result": "-23", "precision": -1}]


def _proof(ids=None):
    full = _api().merkle_evidence(_items())
    return full if ids is None else _api().disclose_evidence(full, ids)


def _verify(proof, files, root=None):
    return _api().verify_disclosure(proof, files, expected_root=root or proof["root_sha256"])


def test_all_records_replay_against_separate_root():
    proof = _proof()
    assert proof["schema"] == "exculpata.proof.v2"
    assert _verify(proof, {"gate": b"42", "wire": b"19", "undisclosed": b"never send this file"})


def test_arithmetic_slice_opens_its_transitive_dependencies_only():
    proof = _proof(["loss"])
    assert {r["id"] for r in proof["records"]} == {"gate", "wire", "net", "loss"}
    assert "undisclosed" not in json.dumps(proof)
    assert _verify(proof, {"gate": b"42", "wire": b"19"})


def test_one_exhibit_has_no_inventory_count_or_variable_tree_depth():
    full = _proof()
    public = _api().disclose_evidence(full, ["gate"])
    lone = _api().disclose_evidence(_api().merkle_evidence(_items()[:1]), ["gate"])
    assert set(public) == {"schema", "root_sha256", "records", "paths"}
    assert public["records"] == _items()[:1]
    assert len(public["paths"]["gate"]) == len(lone["paths"]["gate"]) >= 64
    assert _verify(public, {"gate": b"42"}, full["root_sha256"])


def test_blinding_prevents_recognizing_empty_sibling_branches():
    a, b = _proof(["gate"]), _proof(["gate"])
    assert not set(a["paths"]["gate"]).intersection(b["paths"]["gate"])


def test_missing_opening_is_not_proof_of_the_empty_set():
    with pytest.raises(ValueError):
        _api().disclose_evidence(_proof(), [])


def test_unknown_exhibit_cannot_fall_back_to_export_all():
    with pytest.raises(ValueError):
        _api().disclose_evidence(_proof(), ["foreign"])


def test_shared_key_cannot_rebind_an_original():
    with pytest.raises(ValueError):
        _api().merkle_evidence([*_items(), _source("gate", b"43")])


def test_resealed_wrong_arithmetic_is_rejected_at_admission():
    rows = _items()
    rows[-1]["result"] = "23"
    with pytest.raises(ValueError):
        _api().merkle_evidence(rows)


def test_circular_receipt_dependency_is_rejected_even_if_numerically_consistent():
    rows = _items()
    rows[-2].update(operation="negate", inputs=[{"id": "loss", "value": "-23"}])
    with pytest.raises(ValueError):
        _api().merkle_evidence(rows)


def test_traversal_cannot_be_committed_as_an_original():
    row = _items()[0]
    row["path"] = "originals/../../work-product/notes"
    with pytest.raises(ValueError):
        _api().merkle_evidence([row])


def test_private_extension_cannot_ride_in_an_exhibit():
    with pytest.raises(ValueError):
        _api().merkle_evidence([{**_items()[0], "counsel": "private"}])


def test_wrong_trust_anchor_locks_even_intact_media():
    assert not _verify(_proof(["gate"]), {"gate": b"42"}, "0" * 64)


def test_altered_original_rejects_downstream_opening():
    assert not _verify(_proof(["loss"]), {"gate": b"43", "wire": b"19"})


def test_missing_premise_blocks_even_unchanged_result():
    assert not _verify(_proof(["loss"]), {"gate": b"42"})


def test_removing_record_without_path_is_rejected():
    proof = _proof(["loss"])
    proof["records"] = [r for r in proof["records"] if r["id"] != "net"]
    assert not _verify(proof, {"gate": b"42", "wire": b"19"})


def test_changed_branch_hash_rejected():
    proof = _proof(["gate"])
    proof["paths"]["gate"][0] = "0" * 64
    assert not _verify(proof, {"gate": b"42"})


def test_unchanged_digest_cannot_mask_another_version():
    proof = _proof(["gate"])
    proof["records"][0]["version"] = "later"
    assert not _verify(proof, {"gate": b"42"})


def _core():
    return {"kind": "unsat", "id": "travel", "constraints": [
        {"left": "a", "right": "b", "upper": 4, "refs": ["gate"]},
        {"left": "b", "right": "a", "upper": -5, "refs": ["wire"]},
    ]}


def test_infeasible_core_replays_without_unrelated_exhibit():
    full = _api().merkle_evidence([*_items(), _core()])
    public = _api().disclose_evidence(full, ["travel"])
    assert {r["id"] for r in public["records"]} == {"gate", "wire", "travel"}
    assert _verify(public, {"gate": b"42", "wire": b"19"})


def test_zero_weight_cycle_is_not_impossible():
    core = _core()
    core["constraints"][0]["upper"] = 5
    with pytest.raises(ValueError):
        _api().merkle_evidence([*_items(), core])


def test_nonminimal_negative_cycle_cannot_smuggle_an_unrelated_exhibit():
    core = _core()
    core["constraints"].append({"left": "b", "right": "c", "upper": 6, "refs": ["undisclosed"]})
    with pytest.raises(ValueError):
        _api().merkle_evidence([*_items(), core])


def test_disclosed_archive_verifies_offline_then_refuses_byte_flip(cedar, tmp_path):
    client, _, matter, docs = cedar
    response = client.get(f"/matters/{matter.slug}/courtroom-binder",
                          params={"disclose": docs["pdf"].document_id})
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
        assert len(names) == 3 and "verify_exculpata_proof.py" in names and "proof.json" in names
        assert docs["transcript"].document_id.encode() not in archive.read("proof.json")
        archive.extractall(tmp_path)
    script = tmp_path / "verify_exculpata_proof.py"
    assert script.read_bytes() == Path("tools/verify_exculpata_proof.py").read_bytes()
    command = [sys.executable, "-I", "-S", str(script), str(tmp_path),
               "--root", response.headers["X-Exculpata-Root-SHA256"]]
    assert subprocess.run(command, timeout=15).returncode == 0
    only, = (tmp_path / "originals").iterdir()
    content = only.read_bytes()
    only.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
    assert subprocess.run(command, timeout=15).returncode != 0


def test_projection_template_has_no_case_data_or_private_controls(cedar):
    client, _, matter, docs = cedar
    response = client.get(f"/matters/{matter.slug}/courtroom-binder")
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        html = archive.read("index.html").decode()
        jury = archive.read("jury.html").decode()
        assert "BroadcastChannel" in html and "BroadcastChannel" in jury
        assert "Launch Jury Display" in html and "Publish Exhibit" in html
        assert "connect-src 'none'" in jury and "crypto.subtle.digest" in jury
        assert "work-product" not in jury and "<textarea" not in jury
        assert all(doc.display_name not in jury for doc in docs.values())
        assert matter.display_name not in jury and "http:" not in jury and "https:" not in jury
        assert json.loads(archive.read("proof.json"))["root_sha256"] == response.headers["X-Exculpata-Root-SHA256"]

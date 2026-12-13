"""A preservation snapshot keeps the calculation trail, never live source capabilities."""

import json

import pytest

from case_intelligence.matter_archive_projection import portable
from case_intelligence.proof_bundle import SCHEMA, pack_proof, proof_root


def _saved():
    proof = dict(
        schema=SCHEMA,
        matter_id="synthetic",
        inventory=[],
        claims=[],
        receipts=[],
        spans=[dict(document_id="doc", support_token="a" * 40, excerpt="x" * 18_000)],
        ledger=[],
        coverage={"unreadable": [], "unsearched": [], "partial": [], "bound": []},
        gaps=[],
    )
    proof["root_sha256"] = proof_root(proof)
    return proof


def test_packed_and_plain_historical_proofs_agree_without_live_tokens():
    proof = _saved()
    result = portable({"proof_bundle": pack_proof(proof)}, "synthetic")
    assert result == portable({"proof_bundle": proof}, "synthetic")
    assert "a" * 40 not in json.dumps(result)
    assert result["proof_bundle"]["historical_root_sha256"] == proof["root_sha256"]
    assert result["proof_bundle"]["spans"][0]["support_token"].startswith("reference-")


def test_fail_closed_on_nested_new_fields_and_stale_or_foreign_commitments():
    proof = _saved()
    with pytest.raises(ValueError):
        portable({"proof_bundle": proof}, "unrelated")
    proof["spans"][0]["new_unchecked_payload"] = "secret"
    with pytest.raises(ValueError):
        portable({"proof_bundle": proof}, "synthetic")
    proof["root_sha256"] = proof_root(proof)
    with pytest.raises(ValueError):
        portable({"proof_bundle": pack_proof(proof)}, "synthetic")


def test_untrusted_tool_name_cannot_export_endpoint():
    item = {"total_steps": 1, "tool_counts": {"stress_test_theory": 1}}
    assert portable({"trace_summary": item}, "synthetic")["trace_summary"] == item
    for invalid in (
        {"endpoint/path": 1},
        {"unexpected": {"nested": "data"}},
        {"boom": -1},
    ):
        with pytest.raises(ValueError):
            portable({"trace_summary": {**item, "tool_counts": invalid}}, "synthetic")

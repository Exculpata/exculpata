"""Crestline synthetic element review, provenance separation and adversarial probes."""
from hashlib import sha256

import pytest

from case_intelligence.source_roles import SourceRoleConflict, SourceRoleService
from tests.test_source_roles import ACTOR, DOCUMENT, TOKEN, case as case, update


@pytest.mark.parametrize("role", [
    "charging_document", "defense_background", "discovery_production", "defense_investigation",
])
def test_explicit_origin_persists_in_catalog_and_role_service(case, role):
    store, matter = case
    saved = update(store, matter, 0, role)
    assert saved["revision"] == 1
    assert SourceRoleService(store).read(matter.matter_id, ACTOR, TOKEN)["source_role"] == role
    assert store.source_catalog_record(matter.matter_id, DOCUMENT).source_role == role


def test_stale_reclassification_cannot_promote_an_allegation(case):
    store, matter = case
    current = update(store, matter, 0, "charging_document")
    with pytest.raises(SourceRoleConflict):
        update(store, matter, 0, "discovery_production")
    assert SourceRoleService(store).read(matter.matter_id, ACTOR, TOKEN) == current


def span(doc, text, **values):
    return dict(dict(
        document_id=doc, source_version_id="v1", source_name=doc + ".txt",
        original_sha256=sha256((doc + text).encode()).hexdigest(),
        excerpt=text, excerpt_digest=sha256(text.encode()).hexdigest(),
        support_token=sha256(doc.encode()).hexdigest()[:40], location="p. 4",
        role="discovery_production", witness="Observer", event="gate",
        stance="supporting", recorded_at="2026-09-01T02:00:00Z",
    ), **values)


def charge():
    return span("indictment", "Count 1 | Presence | A red van arrived.", role="charging_document")


def matrix(*records, **kwargs):
    from case_intelligence.trial_theory import compile_matrix
    return compile_matrix([charge(), *records], **kwargs)


def test_two_counts_with_same_element_do_not_merge():
    second = span("charge2", "Count 2 | Presence | A van left.", event="dock", role="charging_document")
    rows = matrix(second, span("call", "A red van arrived."))
    assert [r["count"] for r in rows] == ["Count 1", "Count 2"]
    assert rows[0]["supporting"] and not rows[1]["supporting"]


def test_charge_is_never_its_own_evidence():
    row, = matrix()
    assert row["allegation"] == "A red van arrived."
    assert row["charge"]["document_id"] == "indictment"
    assert not row["supporting"] and "no produced support" in row["gaps"]
    assert row["assessment"] == "unreviewed"


@pytest.mark.parametrize("role", ["defense_background", "defense_investigation", "background", "unclassified"])
def test_even_verbatim_repetition_does_not_turn_context_into_evidence(role):
    row, = matrix(span("note", "A red van arrived.", role=role))
    assert not row["supporting"] and not row["competing"]


def test_two_versions_from_one_witness_do_not_corroborate():
    row, = matrix(span("call", "A red van arrived."), span("report", "A van arrived.", witness="OBSERVER"))
    assert len(row["supporting"]) == 2 and "single witness" in row["gaps"]


def test_distinct_attributed_originals_preserve_individual_locators():
    row, = matrix(span("call", "A red van arrived."), span("report", "A van arrived.", witness="Second"))
    assert "single witness" not in row["gaps"]
    assert {s["document_id"] for s in row["supporting"]} == {"call", "report"}
    assert all([s["location"] == "p. 4" and s["original_sha256"] for s in row["supporting"]])


def test_denying_statement_is_a_counter_not_an_affirmation():
    row, = matrix(span("denial", "No van arrived.", stance="competing"))
    assert not row["supporting"] and row["competing"][0]["excerpt"] == "No van arrived."


def test_uncalibrated_clock_remains_a_gap():
    row, = matrix(span("cad", "A red van arrived at 2026-09-01 01:50."))
    assert "unresolved clock" in row["gaps"]


def test_missing_reference_retains_specific_request():
    row, = matrix(span("report", "See attachment HBR0042.", missing=["HBR0042"]))
    assert any(["HBR0042" in s for s in row["gaps"]])


def test_forged_excerpt_cannot_survive_stale_digest():
    row, = matrix(span("call", "A van arrived.", excerpt_digest="0"*64))
    assert not row["supporting"] and "unverified passage" in row["gaps"]


def test_theory_tree_cites_both_sides_but_never_private_context():
    from case_intelligence.trial_theory import stress_test_theory
    tree = stress_test_theory(matrix(
        span("call", "A red van arrived."),
        span("other", "A blue van arrived.", stance="competing"),
        span("note", "Privileged context.", role="defense_background"),
    ), "No van arrived.")
    branch, = tree["branches"]
    assert branch["attack"]["document_id"] == "call"
    assert branch["rebuttals"][0]["document_id"] == "other"
    assert "Privileged context" not in str(tree)


def test_theory_never_creates_missing_testimony():
    from case_intelligence.trial_theory import stress_test_theory
    tree = stress_test_theory(matrix(), "Assume an eyewitness.")
    assert not tree["branches"] and tree["leads"]


def test_invalid_support_cannot_be_used_as_counter_theory():
    from case_intelligence.trial_theory import stress_test_theory
    tree = stress_test_theory(matrix(span("x", "A van arrived.", original_sha256="")), "No van arrived.")
    assert "A van arrived." not in str(tree) and not tree["branches"]

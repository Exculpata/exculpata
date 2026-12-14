"""Adaptive research must survive a matter exit without live capabilities."""
import json
import zipfile

import pytest

from case_intelligence.matter_archive import build_matter_archive, cleanup_archive
from case_intelligence.matter_archive_projection import portable, project_row, reference
from case_intelligence.matter_archive_schema import exported_columns
from tests.test_derived_text_workflows import ACTOR, source_workflow as source_workflow
from tests.test_matter_archive_workflows import _close


QUESTION = "What does Cedar record?"
TITLE = "Synthetic research"
REASON = "Follow a name, date, phrase, or identifier in this passage; look for corroborating or competing accounts."
TOKEN = "b" * 40
REQUEST = {"kind": "research-request", "workflow": "research", "research_job_id": "research-job-" + "c" * 32}
FOLLOW = {"query": "Cedar", "anchor": "Cedar", "reason": REASON, "support_token": TOKEN}
PASS = {"query": QUESTION, "reason": "Initial reviewer question.", "anchor": "",
        "motivating_support_token": "", "retrieval_outcome": "new_evidence", "status": "supported",
        "candidate_sources": 1, "hit_count": 2, "candidate_passages": 2,
        "analyzed_units": 1, "selected_passages": 1, "new_evidence": 1}


def test_preserve_conversation_and_research_checkpoint_together(source_workflow):
    bench, matter, citation = source_workflow
    store = bench.workspace
    conversation = store.get_conversation(matter.matter_id)
    queued, _ = store.queue_research_job(matter.matter_id, ACTOR, QUESTION, TITLE,
        "research-request-" + "d" * 32, conversation_id=conversation.conversation_id)
    job = store.claim_research_job("synthetic-archive-worker")
    assert queued.job_id == job.job_id
    source = bench._workflow_citation_payload(citation)
    proposal = dict(FOLLOW, support_token=source["support_token"])
    follow = dict(PASS, query="Cedar", anchor="Cedar", reason=REASON,
                  motivating_support_token=source["support_token"], status="duplicate",
                  new_evidence=0, selected_passages=0, analyzed_units=0, retrieval_outcome="no_new_evidence")
    store.finish_research_job(job.job_id, {"summary": "Synthetic saved research.", "passes": [PASS, follow],
        "evidence": [source], "pending_searches": [proposal]})
    _close(bench, matter, ACTOR)
    sources = bench.archive_source_store(matter)
    try:
        artifact = build_matter_archive(bench, matter, ACTOR, source_store=sources)
        try:
            with zipfile.ZipFile(artifact.path) as archive:
                messages = [json.loads(line) for line in archive.read("records/workbench_message.jsonl").splitlines()]
                saved = json.loads(archive.read("records/workbench_research_job.jsonl"))
        finally:
            cleanup_archive(artifact)
    finally:
        sources.close()
    mapped = reference(matter.matter_id, job.job_id)
    assert saved["job_id"] == mapped
    request, response = sorted(messages, key=lambda row: row["ordinal"])
    assert request["payload_json"] == dict(REQUEST, research_job_id=mapped)
    assert response["payload_json"]["research_job_id"] == mapped
    assert response["payload_json"]["research_title"] == TITLE
    assert response["payload_json"]["workflow"] == "research"
    result = saved["result_json"]
    alias = reference(matter.matter_id, source["support_token"])
    assert result["passes"] == [PASS, dict(follow, motivating_support_token=alias)]
    assert result["pending_searches"] == [dict(proposal, support_token=alias)]
    assert result["evidence"][0]["support_token"] == alias
    assert result["evidence"][0]["excerpt"] == citation.excerpt
    for secret in (source["support_token"], job.job_id):
        assert secret not in json.dumps([messages, saved])


def project(table, column, value, **other):
    row = {key: None for key in exported_columns(table)}
    row.update(other)
    row[column] = json.dumps(value)
    return project_row(table, row, "synthetic")[column]


@pytest.mark.parametrize("change,role", [
    ({"workflow": "future"}, "user"), ({"research_job_id": "/local/session"}, "user"),
    ({"research_title": "added"}, "user"), ({"kind": "future"}, "user"), ({}, "assistant"),
    ({"kind": "generated", "research_title": {}}, "assistant"), ({"extra": True}, "user"),
])
def test_research_messages_are_role_and_schema_bound(change, role):
    with pytest.raises(ValueError):
        project("workbench_message", "payload_json", REQUEST | change, role=role)


@pytest.mark.parametrize("change", [
    {"anchor": ["Cedar"]}, {"motivating_support_token": "runtime"}, {"candidate_sources": 3},
    {"hit_count": True}, {"analyzed_units": -1}, {"selected_passages": 0}, {"status": "duplicate"},
    {"retrieval_outcome": "unavailable"}, {"new_evidence": False}, {"extra": "unreviewed"},
])
def test_malformed_research_passes_block_preservation(change):
    with pytest.raises(ValueError):
        project("workbench_research_job", "result_json", {"passes": [PASS | change]})


@pytest.mark.parametrize("change", [
    {"anchor": "Alder"}, {"anchor": None}, {"query": "export everything"},
    {"support_token": "f" * 40}, {"reason": "unverified"}, {"extra": "unreviewed"},
])
def test_unverified_pending_search_rejected(change):
    result = {"pending_searches": [FOLLOW | change], "evidence": [{"support_token": TOKEN, "excerpt": "Cedar"}]}
    with pytest.raises(ValueError):
        project("workbench_research_job", "result_json", result)


@pytest.mark.parametrize("unexpected", [REQUEST, PASS, FOLLOW, {"passes": [PASS]}, {"pending_searches": [FOLLOW]}])
def test_runtime_fields_never_enter_general_schema(unexpected):
    with pytest.raises(ValueError):
        portable({"result": unexpected}, "synthetic")
    with pytest.raises(ValueError):
        project("workbench_research_job", "result_json", {"result": unexpected})


@pytest.mark.parametrize("outcome,hits,status", [
    ("unavailable", None, "retrieval_unavailable"), ("no_new_evidence", 2, "duplicate"), ("zero_hits", 0, "gap"),
])
def test_preserve_absence_without_conflating_zero_and_unknown(outcome, hits, status):
    step = dict(PASS, retrieval_outcome=outcome, hit_count=hits, candidate_passages=hits or 0,
                candidate_sources=int(bool(hits)), status=status, selected_passages=0, new_evidence=0, analyzed_units=0)
    assert project("workbench_research_job", "result_json", {"passes": [step]}) == {"passes": [step]}

"""Synthetic proving and fail-closed tests for Case Assistant Bates direct lookup."""
from __future__ import annotations

import json

import pytest

from case_intelligence.case_assistant import (
    AssistantModelCall,
    AssistantTurn,
    CaseAssistant,
    validate_assistant_tool_payload,
)
from case_intelligence.case_assistant_tools import (
    AssistantAccessError,
    AssistantToolError,
    MatterToolRuntime,
    match_bates_span,
    openai_tool_schemas,
    parse_bates_query,
)
from case_intelligence.modules import ModuleDatabase
from case_intelligence.modules.discovery_review.identifiers import IdentifierRepository
from case_intelligence.workbench_assistant import WorkbenchToolBackend
from tests.test_case_assistant_production_tools import _upload_volume
from tests.test_discovery_review_dat_opt import ACTOR, complete_listing, dat_bytes, opened_review
from tests.test_workflow_quality_handoff import pdf_bytes


def test_bates_schema_and_parser_fail_closed():
    schemas = openai_tool_schemas()
    by_name = {entry["function"]["name"]: entry["function"]["parameters"] for entry in schemas}
    assert "bates" in by_name["list_sources"]["properties"]
    assert "bates" in by_name["read_source"]["properties"]
    assert "document_id" not in by_name["read_source"].get("required", ())
    validate_assistant_tool_payload({"tools": schemas, "messages": [{"role": "user", "content": "Read DEF-000142"}]})

    assert parse_bates_query("DEF-000142") == ("DEF-000142", "DEF-000142")
    assert parse_bates_query("DEF-000142-DEF-000145") == ("DEF-000142", "DEF-000145")
    assert parse_bates_query("PROD0001\u2013PROD0003") == ("PROD0001", "PROD0003")
    assert parse_bates_query("PROD0001 to PROD0003") == ("PROD0001", "PROD0003")
    assert parse_bates_query("PROD0001..PROD0003") == ("PROD0001", "PROD0003")
    assert parse_bates_query("Bates: PROD0002") == ("PROD0002", "PROD0002")
    assert parse_bates_query("Team ID: TEAM0009") == ("TEAM0009", "TEAM0009")

    with pytest.raises(AssistantToolError, match="Reversed"):
        parse_bates_query("PROD0005-PROD0002")
    with pytest.raises(AssistantToolError, match="prefix"):
        parse_bates_query("DEF-0001 to PROD-0002")
    with pytest.raises(AssistantToolError, match="non-empty"):
        parse_bates_query("   ")

    hit = match_bates_span("PROD0001\u2013PROD0003", "PROD0002", "PROD0002")
    assert hit == (True, 2, 2, 3)
    assert match_bates_span("PROD0001\u2013PROD0003", "PROD0004", "PROD0005") == (False, None, None, None)
    assert match_bates_span("Team ID: TEAM0009", "TEAM0009", "TEAM0009")[0] is True


def test_bates_direct_lookup_and_range_reading_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    monkeypatch.setenv("CASE_INTELLIGENCE_OCR_MODE", "disabled")
    dat = dat_bytes(
        ("BEGDOC", "ENDDOC", "NATIVEPATH"),
        [
            ("PROD0001", "PROD0003", "NATIVES\\alpha.pdf"),
            ("PROD0004", "PROD0004", "NATIVES\\beta.pdf"),
            ("PROD0010", "PROD0015", "NATIVES\\ledger.txt"),
        ],
    )
    with opened_review(tmp_path / "runtime") as review:
        _upload_volume(
            review,
            {
                "Vol1/NATIVES/alpha.pdf": pdf_bytes(["Alpha page one.", "Alpha page two key fact.", "Alpha page three."]),
                "Vol1/NATIVES/beta.pdf": pdf_bytes(["Beta single page four."]),
                "Vol1/NATIVES/ledger.txt": b"Synthetic ledger entry not split into 6 pages.\n",
                "Vol1/NATIVES/extra.txt": b"Unproduced team memorandum.\n",
                "Vol1/DATA/records.dat": dat,
            },
        )
        complete_listing(review)
        alpha = review.document("Vol1/NATIVES/alpha.pdf")
        beta = review.document("Vol1/NATIVES/beta.pdf")
        ledger = review.document("Vol1/NATIVES/ledger.txt")
        extra = review.document("Vol1/NATIVES/extra.txt")
        IdentifierRepository(
            ModuleDatabase(review.bench.workspace.connection, review.bench.workspace._lock),
            review.bench.workspace.membership,
        ).assign(review.matter.matter_id, ACTOR, [(extra.document_id, "TEAM0009")])

        backend = WorkbenchToolBackend(review.bench, ACTOR)
        runtime = MatterToolRuntime(review.matter.matter_id, ACTOR, backend)

        # 1. list_sources matches interior Bates numbers and overlapping ranges.
        interior_q = runtime.invoke("list_sources", {"query": "PROD0002", "limit": 10})
        assert [row["document_id"] for row in interior_q["sources"]] == [alpha.document_id]

        range_bates = runtime.invoke("list_sources", {"bates": "PROD0002-PROD0004", "limit": 10})
        assert {row["document_id"] for row in range_bates["sources"]} == {alpha.document_id, beta.document_id}

        # 2. read_source(bates=...) resolves exact page 2 of 3-page PDF PROD0001-PROD0003.
        page2 = runtime.invoke("read_source", {"bates": "PROD0002"})
        assert page2["document_id"] == alpha.document_id
        assert page2["resolved_bates"] == "PROD0001\u2013PROD0003"
        assert page2["bates_page_mapping"] == "exact_page_range"
        assert [p["page_number"] for p in page2["pages"]] == [2]
        assert "Alpha page two key fact." in page2["pages"][0]["text"]

        # 3. Single-document Bates range reads exact pages 2..3.
        pages23 = runtime.invoke("read_source", {"bates": "PROD0002-PROD0003"})
        assert pages23["document_id"] == alpha.document_id
        assert pages23["bates_page_mapping"] == "exact_page_range"
        assert [p["page_number"] for p in pages23["pages"]] == [2, 3]

        # 4. Team ID lookup resolves directly.
        team_read = runtime.invoke("read_source", {"bates": "TEAM0009"})
        assert team_read["document_id"] == extra.document_id
        assert team_read["resolved_bates"] == "Team ID: TEAM0009"
        assert "Unproduced team memorandum." in team_read["pages"][0]["text"]

        # 5. Non-page-aligned Bates span (6 Bates numbers on 1-unit text file) is honest, never guessing.
        ledger_read = runtime.invoke("read_source", {"bates": "PROD0012"})
        assert ledger_read["document_id"] == ledger.document_id
        assert ledger_read["bates_page_mapping"] == "document_level"
        assert ledger_read.get("bates_note")
        assert "Synthetic ledger entry" in ledger_read["pages"][0]["text"]

        # 6. Multi-document spanning range fails closed with actionable matches.
        with pytest.raises(AssistantToolError, match="multiple sources"):
            runtime.invoke("read_source", {"bates": "PROD0002-PROD0004"})

        # 7. Missing Bates or document_id+bates mismatch fails closed.
        with pytest.raises(AssistantAccessError):
            runtime.invoke("read_source", {"bates": "PROD9999"})
        with pytest.raises(AssistantToolError, match="does not match"):
            runtime.invoke("read_source", {"document_id": beta.document_id, "bates": "PROD0002"})
        with pytest.raises(AssistantToolError, match="document_id or bates"):
            runtime.invoke("read_source", {})

        # 8. Source-set scope and unauthorized actors fail closed.
        scoped = MatterToolRuntime(
            review.matter.matter_id, ACTOR, backend, allowed_document_ids=frozenset({beta.document_id})
        )
        with pytest.raises(AssistantAccessError):
            scoped.invoke("read_source", {"bates": "PROD0002"})
        assert scoped.invoke("list_sources", {"bates": "PROD0001-PROD0004"})["total"] == 1
        unauth = MatterToolRuntime(
            review.matter.matter_id, "unauth-actor", WorkbenchToolBackend(review.bench, "unauth-actor")
        )
        with pytest.raises(AssistantAccessError):
            unauth.invoke("read_source", {"bates": "PROD0002"})

        # 9. End-to-end CaseAssistant loop reads directly by Bates and emits verified cited finding.
        class _BatesClient:
            def __init__(self):
                self.calls = 0

            def complete_turn(self, messages, *, tools):
                self.calls += 1
                if self.calls == 1:
                    return AssistantTurn(tool_calls=(AssistantModelCall("b1", "read_source", {"bates": "PROD0002"}),))
                payload = json.loads(messages[-1]["content"])
                p = payload["pages"][0]
                return AssistantTurn(content=json.dumps({
                    "answerable": True,
                    "summary": "PROD0002 records the key fact on page 2.",
                    "findings": [{
                        "text": "Alpha page two key fact.",
                        "citations": [{
                            "document_id": payload["document_id"],
                            "source_name": payload["source_name"],
                            "location": p["location"],
                            "source_version_id": p["source_version_id"],
                            "excerpt_digest": p["excerpt_digest"],
                        }],
                    }],
                    "gaps": [],
                    "competing_accounts": [],
                }))

        inv = CaseAssistant(_BatesClient()).investigate(
            "What does PROD0002 say?",
            MatterToolRuntime(review.matter.matter_id, ACTOR, backend),
        )
        assert inv.answerable is True
        assert len(inv.findings) == 1
        assert inv.findings[0].citations[0].document_id == alpha.document_id

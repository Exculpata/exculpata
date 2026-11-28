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


def test_bates_lookup_preserves_matches_beyond_5000_sources():
    from case_intelligence.case_assistant_tools import SourceSummary

    class _LargeBatesBackend:
        def __init__(self, count: int) -> None:
            self.rows = [
                SourceSummary(
                    document_id=f"doc-{idx:05d}",
                    source_name=f"Synthetic doc {idx:05d}.pdf",
                    kind="pdf",
                    status="ready",
                    page_count=1,
                    path=f"Vol1/doc-{idx:05d}.pdf",
                    bates=f"PROD{idx:05d}",
                )
                for idx in range(1, count + 1)
            ]

        def authorize(self, matter_id: str, actor_id: str) -> bool:
            return matter_id == "m-large" and actor_id == ACTOR

        def list_sources(
            self,
            matter_id: str,
            *,
            query: str = "",
            kind: str = "",
            status: str = "",
            offset: int = 0,
            limit: int = 50,
            document_ids: frozenset[str] | None = None,
        ):
            pool = [r for r in self.rows if document_ids is None or r.document_id in document_ids]
            return pool[offset : offset + limit], len(pool)

    runtime = MatterToolRuntime("m-large", ACTOR, _LargeBatesBackend(5001))
    page = runtime.invoke("list_sources", {"bates": "PROD00001-PROD05001", "offset": 5000, "limit": 10})
    assert page["total"] == 5001
    assert len(page["sources"]) == 1
    assert page["sources"][0]["document_id"] == "doc-05001"
    assert page["sources"][0]["bates"] == "PROD05001"


def test_hyphenated_team_id_resolves_as_single_identifier(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    monkeypatch.setenv("CASE_INTELLIGENCE_OCR_MODE", "disabled")

    assert parse_bates_query("CASE1-DOC0002") == ("CASE1-DOC0002", "CASE1-DOC0002")
    assert parse_bates_query("Team ID: CASE1-DOC0002") == ("CASE1-DOC0002", "CASE1-DOC0002")
    with pytest.raises(AssistantToolError, match="prefix"):
        parse_bates_query("DEF-0001 - PROD-0002")

    with opened_review(tmp_path / "runtime") as review:
        _upload_volume(
            review,
            {"Vol1/NATIVES/memo.txt": b"Hyphenated team identifier synthetic memo.\n"},
        )
        complete_listing(review)
        memo = review.document("Vol1/NATIVES/memo.txt")
        IdentifierRepository(
            ModuleDatabase(review.bench.workspace.connection, review.bench.workspace._lock),
            review.bench.workspace.membership,
        ).assign(review.matter.matter_id, ACTOR, [(memo.document_id, "CASE1-DOC0002")])

        backend = WorkbenchToolBackend(review.bench, ACTOR)
        runtime = MatterToolRuntime(review.matter.matter_id, ACTOR, backend)
        listed = runtime.invoke("list_sources", {"bates": "CASE1-DOC0002"})
        assert listed["total"] == 1
        assert listed["sources"][0]["document_id"] == memo.document_id
        assert listed["sources"][0]["bates"] == "Team ID: CASE1-DOC0002"

        read = runtime.invoke("read_source", {"bates": "CASE1-DOC0002"})
        assert read["document_id"] == memo.document_id
        assert "Hyphenated team identifier synthetic memo." in read["pages"][0]["text"]


def test_numeric_only_bates_and_disambiguation_and_partial_overlap_fail_closed():
    from case_intelligence.case_assistant_tools import SourcePage, SourceReadResult, SourceSummary

    # 1. Numeric-only produced Bates sequences parse and match interior labels.
    assert parse_bates_query("000001\u2013000003") == ("000001", "000003")
    assert parse_bates_query("000001-000003") == ("000001", "000003")
    assert match_bates_span("000001\u2013000003", "000002", "000002") == (True, 2, 2, 3)
    with pytest.raises(AssistantToolError, match="Reversed"):
        parse_bates_query("000005-000002")
    with pytest.raises(AssistantToolError, match="prefix"):
        parse_bates_query("DEF-0001 to 000002")

    class _EdgeBatesBackend:
        def __init__(self) -> None:
            self.rows = [
                SourceSummary("doc-a", "Duplicate A.pdf", "pdf", "ready", 3, "Vol1/a.pdf", "PROD0001\u2013PROD0003"),
                SourceSummary("doc-b", "Duplicate B.pdf", "pdf", "ready", 3, "Vol1/b.pdf", "PROD0001\u2013PROD0003"),
                SourceSummary("doc-num", "Numeric.pdf", "pdf", "ready", 3, "Vol1/num.pdf", "000001\u2013000003"),
            ]

        def authorize(self, matter_id: str, actor_id: str) -> bool:
            return matter_id == "m-edge" and actor_id == ACTOR

        def list_sources(
            self,
            matter_id: str,
            *,
            query: str = "",
            kind: str = "",
            status: str = "",
            offset: int = 0,
            limit: int = 50,
            document_ids: frozenset[str] | None = None,
        ):
            pool = [r for r in self.rows if document_ids is None or r.document_id in document_ids]
            return pool[offset : offset + limit], len(pool)

        def read_source(self, matter_id: str, document_id: str, *, start_page: int = 1, end_page: int | None = None):
            row = next((r for r in self.rows if r.document_id == document_id), None)
            if row is None:
                return None
            last = row.page_count if end_page is None else min(end_page, row.page_count)
            pages = tuple(
                SourcePage(p, f"p. {p}", f"{row.source_name} page {p} body.", f"v-{document_id}", f"d-{document_id}-{p}")
                for p in range(start_page, last + 1)
            )
            return SourceReadResult(
                document_id=row.document_id,
                source_name=row.source_name,
                total_pages=row.page_count,
                pages=pages,
            )

    runtime = MatterToolRuntime("m-edge", ACTOR, _EdgeBatesBackend())

    # 1b. Numeric-only interior read maps cleanly to page 2.
    num_read = runtime.invoke("read_source", {"bates": "000002"})
    assert num_read["document_id"] == "doc-num"
    assert num_read["bates_page_mapping"] == "exact_page_range"
    assert [p["page_number"] for p in num_read["pages"]] == [2]

    # 2. Ambiguous duplicate Bates without document_id fails closed, while supplying document_id disambiguates and maps page 2.
    with pytest.raises(AssistantToolError, match="multiple sources"):
        runtime.invoke("read_source", {"bates": "PROD0002"})
    disambig = runtime.invoke("read_source", {"document_id": "doc-a", "bates": "PROD0002"})
    assert disambig["document_id"] == "doc-a"
    assert disambig["bates_page_mapping"] == "exact_page_range"
    assert [p["page_number"] for p in disambig["pages"]] == [2]
    with pytest.raises(AssistantToolError, match="does not match"):
        runtime.invoke("read_source", {"document_id": "doc-num", "bates": "PROD0002"})

    # 3. Partial-overlap range extending beyond the resolved document fails closed instead of claiming exact_page_range.
    scoped = MatterToolRuntime("m-edge", ACTOR, _EdgeBatesBackend(), allowed_document_ids=frozenset({"doc-a"}))
    with pytest.raises(AssistantToolError, match="extends beyond"):
        scoped.invoke("read_source", {"bates": "PROD0002-PROD0099"})
    with pytest.raises(AssistantToolError, match="extends beyond"):
        runtime.invoke("read_source", {"document_id": "doc-a", "bates": "PROD0000-PROD0002"})
    # list_sources still reports overlapping sources for coverage discovery.
    assert scoped.invoke("list_sources", {"bates": "PROD0002-PROD0099"})["total"] == 1



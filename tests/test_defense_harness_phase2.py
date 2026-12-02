"""Synthetic regressions for 100X Defense Harness Phase 2 (and follow-up #633)."""
from __future__ import annotations

import io
import json
from fastapi.testclient import TestClient

from case_intelligence.case_assistant import (
    AnthropicAssistantClient,
    AssistantFinding,
    AssistantInvestigationResult,
    GeminiAssistantClient,
    _compact_tool_messages,
)
from case_intelligence.case_assistant_proposals import (
    CATEGORY_STORAGE,
    PROPOSAL_CATEGORIES,
    build_verified_proposals,
)
from case_intelligence.case_assistant_tools import (
    MAX_CALC_INPUTS,
    MatterToolRuntime,
    SourceRef,
    run_calculation,
)
from case_intelligence.solo_runtime import (
    SoloConfig,
    build_solo_app,
    seed_solo_demo_matter,
    sync_solo_production_index,
)
from case_intelligence.workbench_assistant import (
    WorkbenchToolBackend,
    assistant_max_calls,
)


def test_progressive_context_compaction_keeps_recent_turns_and_receipts():
    messages: list[dict[str, object]] = [
        {"role": "system", "content": "Defense system prompt."},
        {"role": "user", "content": "Investigate ledger."},
    ]
    for i in range(6):
        big_text = f"Row {i} synthetic ledger entry " + ("x" * 1500)
        messages.append({
            "role": "tool",
            "tool_call_id": f"call-{i}",
            "name": "read_source",
            "content": json.dumps({
                "document_id": f"doc-{i}",
                "source_name": f"file_{i}.txt",
                "pages": [{"document_id": f"doc-{i}", "source_name": f"file_{i}.txt", "location": "Page 1", "text": big_text}],
                "calculation": {"receipt_id": f"calc-{i}", "operation": "sum", "result": str(i * 10), "unit": "USD"},
            }),
        })
    compacted = _compact_tool_messages(messages, keep_recent_tool_turns=4, char_budget=2000)
    # Earlier 2 tool messages are compacted into stubs preserving identifiers & receipt metadata.
    for idx in (2, 3):
        stub = json.loads(compacted[idx]["content"])
        assert stub["compacted"] is True
        assert stub["document_id"] == f"doc-{idx - 2}"
        assert stub["calculation"]["receipt_id"] == f"calc-{idx - 2}"
        assert stub["refs"][0]["location"] == "Page 1"
    # Last 4 tool messages remain verbatim.
    for idx in (4, 5, 6, 7):
        raw = json.loads(compacted[idx]["content"])
        assert "compacted" not in raw
        assert "xxx" in raw["pages"][0]["text"]


def test_scalable_calculation_receipts_and_cloud_call_budgets():
    assert MAX_CALC_INPUTS == 5_000
    inputs = [
        {
            "label": f"row_{i}",
            "value": "1.50",
            "source_refs": [{"document_id": "doc-ledger", "source_name": "ledger.csv", "location": f"Row {i}"}],
        }
        for i in range(1_200)
    ]
    receipt = run_calculation("sum", inputs=inputs, unit="USD", precision=2, receipt_id="calc-big")
    assert receipt.result == "1800"
    assert len(receipt.inputs) == 1_200

    assert assistant_max_calls(None) == 40
    anth = AnthropicAssistantClient("http://127.0.0.1:8790", "claude-sonnet-4-20250514")
    gem = GeminiAssistantClient("http://127.0.0.1:8790", "gemini-2.5-pro")
    assert assistant_max_calls(anth) == 80
    assert assistant_max_calls(gem) == 80


def test_investigation_plan_proposal_category():
    assert "investigation_plan" in PROPOSAL_CATEGORIES
    assert CATEGORY_STORAGE["investigation_plan"] == ("note", "suggested")
    ref = SourceRef("doc-1", "memo.txt", "Page 1", "ver-1", "dig-1")
    result = AssistantInvestigationResult(
        answerable=True,
        summary="Checked ledger.",
        findings=(AssistantFinding("Verified initial ledger.", (ref,)),),
        omitted_findings=0,
        gaps=(),
        competing_accounts=(),
        citations=(ref,),
        receipts={},
        trace=(),
        turns_used=1,
        elapsed_ms=5,
    )
    proposals = build_verified_proposals(
        result,
        raw_proposals=[{
            "category": "investigation_plan",
            "title": "Coverage checkpoint: wire exhibits remaining",
            "detail": "Checked cap table; next check wire attachments.",
            "citations": [{"document_id": "doc-1", "location": "Page 1"}],
        }],
    )
    assert any(p.category == "investigation_plan" for p in proposals)


def test_phase2_tools_and_issue_633_coverage_regressions(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "meridian-p2", port=8788, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        sync_solo_production_index(app)
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        store = bench.source_store(matter)

        # Create two synthetic docs to test #633 out-of-scope admitted Bates distinction + cross_reference_entity.
        doc_in, _ = store.store_stream(
            "PROD0001_selected.txt",
            "text/plain",
            io.BytesIO(b"Maren Holt referenced PROD0002 and truly missing PROD9999."),
        )
        doc_out, _ = store.store_stream(
            "PROD0002_admitted_elsewhere.txt",
            "text/plain",
            io.BytesIO(b"Admitted document outside the selected source set."),
        )

        # #633: Scoped audit_missing_references distinguishes out-of-scope admitted PROD0002 from missing PROD9999.
        scoped_rt = MatterToolRuntime(
            matter.matter_id,
            actor_id,
            WorkbenchToolBackend(bench, actor_id),
            allowed_document_ids=frozenset({doc_in.document_id}),
        )
        scoped_audit = scoped_rt.invoke("audit_missing_references", {}, call_id="a-scoped")
        missing_tokens = {r["normalized_bates"] for r in scoped_audit["missing_references"]}
        oos_tokens = {r["normalized_bates"] for r in scoped_audit["out_of_scope_references"]}
        assert "PROD9999" in missing_tokens
        assert "PROD0002" not in missing_tokens
        assert "PROD0002" in oos_tokens

        # #633: Non-ready states (e.g. needs_ocr) are counted in unavailable_count alongside failed.
        doc_out.state = "needs_ocr"
        unscoped_rt = MatterToolRuntime(matter.matter_id, actor_id, WorkbenchToolBackend(bench, actor_id))
        unscoped_audit = unscoped_rt.invoke("audit_missing_references", {}, call_id="a-unscoped")
        unavail_states = {u["state"] for u in unscoped_audit["unavailable_sources"]}
        assert "needs_ocr" in unavail_states
        assert "failed" in unavail_states

        # cross_reference_entity sweeps saved entity + aliases across discovery and enforces document scope.
        ent = bench.assertion_service(matter).entities.create(
            matter.matter_id,
            actor_id,
            entity_type="person",
            display_name="Maren Holt",
            aliases="Holt",
        )
        xref = unscoped_rt.invoke("cross_reference_entity", {"entity_id": ent["entity_id"], "limit": 10}, call_id="x1")
        assert xref["found"] is True
        assert "Maren Holt" in xref["terms_searched"]
        assert xref["total"] >= 1
        assert len(xref["source_refs"]) >= 1

        scoped_xref = scoped_rt.invoke("cross_reference_entity", {"entity_id": ent["entity_id"]}, call_id="x2")
        assert {h["document_id"] for h in scoped_xref["hits"]} <= {doc_in.document_id}

        # read_full_text_findings returns clean structured empty state when no full-text review runs exist.
        ft = unscoped_rt.invoke("read_full_text_findings", {}, call_id="ft1")
        assert ft["runs"] == []
        assert ft["decisions"] == []
        assert ft["total"] == 0
        assert ft["has_more"] is False

        # #633: list_witness_inconsistencies exposes total, omitted, upstream_not_shown, has_more.
        incons = unscoped_rt.invoke("list_witness_inconsistencies", {"limit": 10}, call_id="i1")
        assert {"count", "total", "omitted", "upstream_not_shown", "has_more"} <= set(incons)


def test_compaction_preserves_top_level_calculate_receipts():
    messages: list[dict[str, object]] = [
        {"role": "system", "content": "System."},
        {
            "role": "tool",
            "tool_call_id": "c-calc",
            "name": "calculate",
            "content": json.dumps({
                "receipt_id": "calc-7",
                "operation": "percent",
                "expression": "100000 / 1250000 * 100",
                "result": "8",
                "unit": "%",
                "inputs": [{"label": "a", "value": "100000", "source_refs": []}],
            }),
        },
        *[
            {"role": "tool", "tool_call_id": f"c-{i}", "name": "read_source", "content": "y" * 2000}
            for i in range(4)
        ],
    ]
    compacted = _compact_tool_messages(messages, keep_recent_tool_turns=4, char_budget=1000)
    calc_stub = json.loads(compacted[1]["content"])
    assert calc_stub["compacted"] is True
    assert calc_stub["receipt_id"] == "calc-7"
    assert calc_stub["operation"] == "percent"
    assert calc_stub["result"] == "8"
    assert calc_stub["unit"] == "%"


def test_read_full_text_findings_populates_review_run_and_scoped_offsets():
    from types import SimpleNamespace
    from case_intelligence.store_records import ReviewRunRecord
    from case_intelligence.workbench_assistant_investigations import read_full_text_findings

    run = ReviewRunRecord(
        run_id="run-1", matter_id="m-1", actor_id="a-1", criterion_id="crit-1",
        criterion_version_id="cv-1", source_set_id=None, run_kind="full", state="completed",
        stage="done", attempts=1, worker_id=None, cancellation_requested=0,
        snapshot_count=10, reviewed_count=10, included_count=10, excluded_count=0,
        attention_count=0, message="", created_at="2026-01-01T00:00:00Z",
        started_at="2026-01-01T00:00:01Z", last_claimed_at=None, finished_at="2026-01-01T00:01:00Z",
        updated_at="2026-01-01T00:01:00Z",
    )
    decisions = [
        SimpleNamespace(
            document_id=f"doc-{i}", source_name=f"s_{i}.txt",
            machine_decision="included", human_decision="", rationale=f"Match {i}",
        )
        for i in range(10)
    ]

    class _FakeWorkspace:
        def review_runs(self, matter_id, actor_id):
            return (run,)

        def review_decisions(self, matter_id, actor_id, run_id, *, page=1, page_size=100, decision_filter=""):
            return SimpleNamespace(items=tuple(decisions), total=10, page=1, page_size=100, total_pages=1, counts={"included": 10})

    backend = SimpleNamespace(bench=SimpleNamespace(workspace=_FakeWorkspace()), actor_id="a-1")
    # Unscoped arbitrary offset/limit (limit=3, offset=0 then offset=3)
    p1 = read_full_text_findings(backend, "m-1", limit=3, offset=0)
    assert p1["runs"][0]["criterion_id"] == "crit-1"
    assert p1["runs"][0]["snapshot_count"] == 10
    assert [d["document_id"] for d in p1["decisions"]] == ["doc-0", "doc-1", "doc-2"]
    assert p1["total"] == 10
    assert p1["omitted"] == 7
    assert p1["has_more"] is True

    p2 = read_full_text_findings(backend, "m-1", limit=3, offset=3)
    assert [d["document_id"] for d in p2["decisions"]] == ["doc-3", "doc-4", "doc-5"]
    assert p2["omitted"] == 4

    # Scoped to 1 document: counts, total, and omitted reflect only the selected population.
    scoped = read_full_text_findings(backend, "m-1", limit=10, offset=0, document_ids=frozenset({"doc-4"}))
    assert [d["document_id"] for d in scoped["decisions"]] == ["doc-4"]
    assert scoped["total"] == 1
    assert scoped["counts"]["included"] == 1
    assert scoped["omitted"] == 0
    assert scoped["has_more"] is False


def test_compaction_preserves_grouped_query_table_receipts():
    messages: list[dict[str, object]] = [
        {"role": "system", "content": "System."},
        {
            "role": "tool",
            "tool_call_id": "c-grp",
            "name": "query_table",
            "content": json.dumps({
                "document_id": "doc-tbl",
                "calculation": {"receipt_id": "calc-1", "operation": "sum", "result": "100", "unit": "USD"},
                "groups": [
                    {"group": "Vendor A", "count": 2, "calculation": {"receipt_id": "calc-1", "operation": "sum", "result": "100", "unit": "USD"}},
                    {"group": "Vendor B", "count": 3, "calculation": {"receipt_id": "calc-2", "operation": "sum", "result": "250", "unit": "USD"}},
                ],
                "rows": [{"text": "z" * 2000}],
            }),
        },
        *[
            {"role": "tool", "tool_call_id": f"c-{i}", "name": "read_source", "content": "w" * 2000}
            for i in range(4)
        ],
    ]
    compacted = _compact_tool_messages(messages, keep_recent_tool_turns=4, char_budget=1000)
    stub = json.loads(compacted[1]["content"])
    assert stub["compacted"] is True
    assert len(stub["groups"]) == 2
    assert stub["groups"][1]["group"] == "Vendor B"
    assert stub["groups"][1]["calculation"]["receipt_id"] == "calc-2"
    assert stub["groups"][1]["calculation"]["result"] == "250"


def test_compaction_preserves_scoped_coverage_warnings_and_exclusions():
    messages: list[dict[str, object]] = [
        {"role": "system", "content": "System."},
        {
            "role": "tool",
            "tool_call_id": "c-inconsistencies",
            "name": "list_witness_inconsistencies",
            "content": json.dumps({
                "total": 0,
                "count": 0,
                "omitted": 0,
                "has_more": False,
                "scoped_coverage_incomplete": True,
                "upstream_not_shown": 10,
                "items": [{"note": "z" * 1500}],
            }),
        },
        {
            "role": "tool",
            "tool_call_id": "c-xref",
            "name": "cross_reference_entity",
            "content": json.dumps({
                "entity_id": "ent-1",
                "total": 1050,
                "omitted": 50,
                "upstream_omitted": 50,
                "excluded_unavailable_count": 3,
                "has_more": True,
                "hits": [{"excerpt": "y" * 1500}],
            }),
        },
        *[
            {"role": "tool", "tool_call_id": f"c-{i}", "name": "read_source", "content": "w" * 2000}
            for i in range(4)
        ],
    ]
    compacted = _compact_tool_messages(messages, keep_recent_tool_turns=4, char_budget=1000)
    inc_stub = json.loads(compacted[1]["content"])
    assert inc_stub["compacted"] is True
    assert inc_stub["scoped_coverage_incomplete"] is True
    assert inc_stub["upstream_not_shown"] == 10

    xref_stub = json.loads(compacted[2]["content"])
    assert xref_stub["compacted"] is True
    assert xref_stub["upstream_omitted"] == 50
    assert xref_stub["excluded_unavailable_count"] == 3


def test_cross_reference_entity_encodes_punctuated_and_operator_aliases_as_literals(tmp_path, monkeypatch):
    from case_intelligence.exact_search import parse_query
    from case_intelligence.workbench_assistant_investigations import _encode_exact_literal_query

    # Verify literal encoder produces valid exact-search phrases for punctuation and operators.
    for raw in ("Maren J. Holt", "Holt, Maren", "A & B", 'Smith AND "Chief" (Retired)', "OR"):
        encoded = _encode_exact_literal_query(raw)
        assert encoded is not None
        parsed = parse_query(encoded)
        assert parsed.normalized
    assert _encode_exact_literal_query("---") is None

    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "xref-literal", port=8792, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        store = bench.source_store(matter)

        doc_a, _ = store.store_stream(
            "alias_punct.txt",
            "text/plain",
            io.BytesIO(b"Memo signed by Maren J. Holt on behalf of A & B regarding Smith AND Jones."),
        )
        ent = bench.assertion_service(matter).entities.create(
            matter.matter_id,
            actor_id,
            entity_type="person",
            display_name="Maren J. Holt",
            aliases="\n".join(["Holt, Maren", "A & B", "Smith AND Jones", '"Chief" (Retired)', "---"]),
        )
        rt = MatterToolRuntime(matter.matter_id, actor_id, WorkbenchToolBackend(bench, actor_id))
        out = rt.invoke("cross_reference_entity", {"entity_id": ent["entity_id"], "limit": 20}, call_id="xr-lit")
        assert out["found"] is True
        assert out["total"] >= 1
        assert any(h["document_id"] == doc_a.document_id for h in out["hits"])


def test_read_full_text_findings_exposes_checkpointed_range_findings_and_citations(tmp_path, monkeypatch):
    from case_intelligence.full_text_review import FullTextReviewLedger

    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "ftr-range", port=8793, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        store = bench.source_store(matter)
        doc, _ = store.store_stream(
            "range_review_exhibit.txt",
            "text/plain",
            io.BytesIO(b"Synthetic transfer of 400 shares recorded on March 14."),
        )
        bench._sync_source_catalog(matter, list(store.documents.values()))
        _, version = bench.workspace.create_review_criterion(
            matter.matter_id, actor_id, title="Equity transfers", instructions="Identify equity transfers.",
        )
        run = bench.workspace.queue_review_run(
            matter.matter_id, actor_id, version.criterion_version_id,
            run_kind="full",
            review_mode="full_text",
        )
        claimed = bench.workspace.claim_review_run("worker-synth")
        assert claimed is not None and claimed.run_id == run.run_id

        decisions = bench.workspace.review_decisions(matter.matter_id, actor_id, run.run_id, page=1, page_size=100).items
        decision = next(d for d in decisions if d.document_id == doc.document_id)
        ledger = FullTextReviewLedger(bench.workspace)
        units = list(doc.iter_parsed_units())
        ledger.inventory(claimed, decision, units, current_source=lambda: True)
        chunks = ledger.unit_chunks(run.run_id, doc.document_id, 1)
        assert chunks
        recorded = ledger.record(
            claimed,
            decision,
            chunks[0],
            state="processed",
            label="include",
            rationale="Found 400-share equity transfer dated March 14.",
            current_source=lambda: True,
        )
        assert recorded is True
        bench.workspace.record_review_decision(
            run.run_id,
            doc.document_id,
            decision="included",
            rationale="Reviewed 1 extracted text ranges; 1 matched.",
        )

        rt = MatterToolRuntime(matter.matter_id, actor_id, WorkbenchToolBackend(bench, actor_id))
        out = rt.invoke("read_full_text_findings", {"run_id": run.run_id, "limit": 20}, call_id="ft-1")
        assert out["selected_run_id"] == run.run_id
        assert out["range_total"] == 1
        assert out["range_omitted"] == 0
        assert len(out["range_findings"]) == 1
        rf = out["range_findings"][0]
        assert rf["document_id"] == doc.document_id
        assert rf["decision"] == "include"
        assert "400-share equity transfer" in rf["rationale"]
        assert rf["location"]
        assert out["source_refs"]
        assert out["source_refs"][0]["document_id"] == doc.document_id
        assert out["source_refs"][0]["location"] == rf["location"]
        # Ledger range leads must NOT be registered as inspected until read_source validates the original span.
        assert not any(ref.document_id == doc.document_id for ref in rt.inspected_refs)
        from case_intelligence.case_assistant import verify_assistant_answer
        uninspected = verify_assistant_answer(
            {
                "answerable": True,
                "summary": "Equity transfer occurred.",
                "findings": [{"text": "Equity transfer occurred.", "citations": [{"document_id": doc.document_id, "location": rf["location"]}]}],
                "gaps": [],
                "competing_accounts": [],
            },
            rt,
            {},
            (),
            turns_used=1,
            budget_exhausted=False,
            elapsed_ms=1,
        )
        assert uninspected.answerable is False
        assert uninspected.omitted_findings == 1

        # Scoped query excluding doc hides its range findings.
        scoped_rt = MatterToolRuntime(
            matter.matter_id, actor_id, WorkbenchToolBackend(bench, actor_id),
            allowed_document_ids=frozenset({"other-doc"}),
        )
        scoped_out = scoped_rt.invoke("read_full_text_findings", {"run_id": run.run_id, "limit": 20}, call_id="ft-2")
        assert scoped_out["range_total"] == 0
        assert scoped_out["range_findings"] == []
        assert scoped_out["source_refs"] == []

        # Invalidated ranges must not emit source_refs leads.
        ledger.invalidate(claimed, doc.document_id)
        inv_out = rt.invoke("read_full_text_findings", {"run_id": run.run_id, "limit": 20}, call_id="ft-3")
        assert inv_out["source_refs"] == []


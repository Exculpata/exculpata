"""Synthetic regressions for 100X Defense Harness Phase 1."""
from __future__ import annotations

import io
import json

from fastapi.testclient import TestClient

from case_intelligence.case_assistant import (
    ASSISTANT_FINAL_SCHEMA,
    AssistantModelCall,
    AssistantTurn,
    CaseAssistant,
    OpenAIAssistantClient,
)
from case_intelligence.case_assistant_tools import MatterToolRuntime, SourceRef, openai_tool_schemas
from case_intelligence.solo_runtime import (
    SoloConfig,
    build_solo_app,
    seed_solo_demo_matter,
    sync_solo_production_index,
)
from case_intelligence.workbench_assistant import WorkbenchToolBackend


def test_openai_assistant_client_sends_strict_final_schema_and_prompt_cache_key():
    sent_payloads: list[dict[str, object]] = []

    class _FakeResponse:
        def __init__(self, body: bytes) -> None:
            self._buf = io.BytesIO(body)

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

    class _FakeOpener:
        def open(self, request, *, timeout):
            sent_payloads.append(json.loads(request.data.decode("utf-8")))
            body = json.dumps({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "answerable": False,
                            "summary": "No verified findings.",
                            "findings": [],
                            "gaps": [],
                            "competing_accounts": [],
                            "proposals": [],
                        })
                    }
                }]
            }).encode("utf-8")
            return _FakeResponse(body)

    client = OpenAIAssistantClient(
        "http://127.0.0.1:8790",
        "gpt-4o",
        opener=_FakeOpener(),
        schema_server="openai",
        prompt_cache_key="exculpata-deadbeef01234567",
    )
    # Tool turn: sends tools + prompt_cache_key, omits response_format.
    client.complete_turn([{"role": "user", "content": "Check ledger"}], tools=openai_tool_schemas())
    assert "tools" in sent_payloads[0]
    assert "response_format" not in sent_payloads[0]
    assert sent_payloads[0]["prompt_cache_key"] == "exculpata-deadbeef01234567"

    # Final synthesis turn (tools=()): sends strict response_format + prompt_cache_key.
    client.complete_turn([{"role": "user", "content": "Return JSON"}], tools=())
    assert "tools" not in sent_payloads[1]
    assert sent_payloads[1]["response_format"]["type"] == "json_schema"
    assert sent_payloads[1]["response_format"]["json_schema"]["name"] == "case_assistant_answer"
    assert sent_payloads[1]["response_format"]["json_schema"]["strict"] is True
    assert sent_payloads[1]["prompt_cache_key"] == "exculpata-deadbeef01234567"

    # Strict citation schemas allow exact source_version_id disambiguation and proposal calculation_ids.
    finding_cite = ASSISTANT_FINAL_SCHEMA["properties"]["findings"]["items"]["properties"]["citations"]["items"]
    proposal_item = ASSISTANT_FINAL_SCHEMA["properties"]["proposals"]["items"]
    proposal_cite = proposal_item["properties"]["citations"]["items"]
    assert "source_version_id" in finding_cite["properties"]
    assert "source_version_id" in finding_cite["required"]
    assert "source_version_id" in proposal_cite["properties"]
    assert "source_version_id" in proposal_cite["required"]
    assert "calculation_ids" in proposal_item["properties"]
    assert "calculation_ids" in proposal_item["required"]


def test_case_assistant_repairs_non_json_prose_with_strict_final_turn():
    calls: list[int] = []

    class _ProseThenJsonClient:
        def complete_turn(self, messages, *, tools):
            calls.append(len(tools))
            if len(calls) == 1:
                return AssistantTurn(content="Here is a prose summary without JSON.", tool_calls=())
            return AssistantTurn(
                content=json.dumps({
                    "answerable": False,
                    "summary": "Repaired structured abstention.",
                    "findings": [],
                    "gaps": ["DEF000011 missing from production."],
                    "competing_accounts": [],
                    "proposals": [],
                }),
                tool_calls=(),
            )

    class _EmptyBackend:
        def authorize(self, matter_id, actor_id):
            return True

    runtime = MatterToolRuntime("m-1", "actor-1", _EmptyBackend())
    result = CaseAssistant(_ProseThenJsonClient()).investigate("Audit missing exhibits", runtime)
    assert len(calls) == 2
    assert calls[0] > 0
    assert calls[1] == 0
    assert "DEF000011 missing from production." in result.gaps


def test_defense_harness_tools_on_meridian_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "meridian-p1", port=8786, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        sync_solo_production_index(app)
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        backend = WorkbenchToolBackend(bench, actor_id)
        runtime = MatterToolRuntime(matter.matter_id, actor_id, backend)

        # 1. audit_missing_references detects DEF000011 & DEF000012 cited in text but absent from production.
        audit = runtime.invoke("audit_missing_references", {}, call_id="c-audit")
        normalized = {item["normalized_bates"] for item in audit["missing_references"]}
        assert "DEF000011" in normalized
        assert "DEF000012" in normalized
        assert audit["unavailable_count"] == 1
        assert audit["calculation"]["operation"] == "reference_audit"
        assert int(audit["calculation"]["result"]) >= 3

        # 1b. Audit-only investigation citing reference_audit calculation_id survives verification.
        first_ref = audit["source_refs"][0]

        class _AuditOnlyModel:
            def __init__(self) -> None:
                self.step = 0

            def complete_turn(self, messages, *, tools):
                self.step += 1
                if self.step == 1:
                    return AssistantTurn(tool_calls=(AssistantModelCall("c1", "audit_missing_references", {}),))
                calc_id = json.loads(messages[-1]["content"])["calculation"]["receipt_id"]
                return AssistantTurn(
                    content=json.dumps({
                        "answerable": True,
                        "summary": "Reference audit found missing Bates references.",
                        "findings": [{
                            "text": f"The reference audit identified {audit['missing_reference_count']} missing Bates references and {audit['unavailable_count']} unavailable source.",
                            "citations": [{
                                "document_id": first_ref["document_id"],
                                "source_name": first_ref["source_name"],
                                "location": first_ref["location"],
                                "source_version_id": first_ref["source_version_id"],
                            }],
                            "calculation_ids": [calc_id],
                        }],
                        "gaps": [],
                        "competing_accounts": [],
                        "proposals": [],
                    }),
                    tool_calls=(),
                )

        audit_rt = MatterToolRuntime(matter.matter_id, actor_id, WorkbenchToolBackend(bench, actor_id))
        audit_result = CaseAssistant(_AuditOnlyModel()).investigate("Audit missing references", audit_rt)
        assert audit_result.answerable is True
        assert len(audit_result.findings) == 1
        assert len(audit_result.findings[0].calculation_ids) == 1

        # 2. get_case_knowledge(section="purpose") reads saved objective and background from matter_purpose().
        bench.workspace.update_matter_purpose(
            matter.matter_id,
            actor_id,
            expected_revision=0,
            objective="Verify equity ownership percentage after dilution.",
            background="Synthetic defense review of Meridian Coastal Holdings.",
            request_id="req-purpose-1",
        )
        purpose = runtime.invoke("get_case_knowledge", {"section": "purpose"}, call_id="c-purpose")
        assert purpose["purpose"]["objective"] == "Verify equity ownership percentage after dilution."
        assert purpose["purpose"]["background"] == "Synthetic defense review of Meridian Coastal Holdings."
        assert purpose["purpose"]["revision"] == 1
        assert purpose["purpose"]["reviewer_context_only"] is True

        # 3. Bates interval resolution: PROD0005 inside PROD0001–PROD0010 is NOT flagged as missing.
        store = bench.source_store(matter)
        doc_ids = list(store.documents)
        monkeypatch.setattr(
            backend,
            "_document_bates_map",
            lambda _mid, _dids: {doc_ids[0]: "PROD0001–PROD0010"},
        )
        store.store_stream(
            "range_check.txt",
            "text/plain",
            io.BytesIO(b"See PROD0005 (inside range) and PROD0099 (outside range)."),
        )
        range_audit = backend.audit_missing_references(matter.matter_id)
        range_missing = {item["normalized_bates"] for item in range_audit["missing_references"]}
        assert "PROD0005" not in range_missing
        assert "PROD0099" in range_missing


def test_evidence_graph_and_inconsistencies_scope_citations_and_pagination(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "graph-p1", port=8787, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        store = bench.source_store(matter)
        doc_a, _ = store.store_stream(
            "statement_a.txt",
            "text/plain",
            io.BytesIO(b"Witness Alex Mercer stated the meeting occurred at 9:00 AM near the harbor gate."),
        )
        doc_b, _ = store.store_stream(
            "statement_b.txt",
            "text/plain",
            io.BytesIO(b"Witness Alex Mercer later stated the meeting occurred at 11:30 AM near the harbor gate."),
        )
        unit_a = next(iter(doc_a.iter_parsed_units()))
        unit_b = next(iter(doc_b.iter_parsed_units()))
        backend = WorkbenchToolBackend(bench, actor_id)
        cit_a = backend._unit_citation(matter, store, doc_a, 1, unit_a)
        cit_b = backend._unit_citation(matter, store, doc_b, 1, unit_b)

        assertion_svc = bench.assertion_service(matter)
        ent_svc = assertion_svc.entities
        # Create 102 synthetic entities so Zeta Synthetic Witness sits beyond page 1 (>100).
        for idx in range(101):
            ent_svc.create(
                matter.matter_id,
                actor_id,
                entity_type="person",
                display_name=f"Alpha Witness {idx:03d}",
                aliases="",
            )
        zeta = ent_svc.create(
            matter.matter_id,
            actor_id,
            entity_type="person",
            display_name="Zeta Synthetic Witness",
            aliases="Alex Mercer",
        )
        created_assertion = assertion_svc.create(
            matter.matter_id,
            actor_id,
            support=cit_a.support_token,
            attributed_to="Alex Mercer",
            roles=[{
                "entity_id": zeta["entity_id"],
                "expected_revision": zeta["revision"],
                "role": "witness",
            }],
            record_type="event",
            title="Harbor gate meeting time",
            statement="Meeting timing at the harbor gate.",
            raw_date="2025-03-14",
            sort_date="2025-03-14",
        )
        assert created_assertion["assertion_id"]
        assertion_svc.attach(
            matter.matter_id,
            actor_id,
            created_assertion["assertion_id"],
            expected_revision=created_assertion["revision"],
            support=cit_b.support_token,
            stance="competing",
            attributed_to="Alex Mercer",
        )

        # 1. Name search paginates past 100 entities to find Zeta Synthetic Witness and registers citations.
        unscoped_rt = MatterToolRuntime(matter.matter_id, actor_id, backend)
        graph = unscoped_rt.invoke("get_evidence_graph", {"name_query": "Zeta Synthetic Witness"}, call_id="g1")
        assert graph["found"] is True
        assert graph["entity_id"] == zeta["entity_id"]
        assert len(graph["source_refs"]) == 2
        resolved_ref = SourceRef(
            graph["source_refs"][0]["document_id"],
            graph["source_refs"][0]["source_name"],
            graph["source_refs"][0]["location"],
            graph["source_refs"][0]["source_version_id"],
            graph["source_refs"][0]["excerpt_digest"],
        )
        registered_wc = backend.citation_for_ref(resolved_ref)
        assert registered_wc is not None
        assert not registered_wc.chunk_id.startswith("acct-")
        assert bench._current_workflow_citation(matter, registered_wc) is not None

        # 2. Graph-only CaseAssistant investigation survives verify_assistant_answer().
        class _GraphOnlyModel:
            def __init__(self) -> None:
                self.step = 0

            def complete_turn(self, messages, *, tools):
                self.step += 1
                if self.step == 1:
                    return AssistantTurn(
                        tool_calls=(AssistantModelCall("g1", "get_evidence_graph", {"name_query": "Zeta Synthetic Witness"}),)
                    )
                payload = json.loads(messages[-1]["content"])
                ref = next(r for r in payload["source_refs"] if r["source_name"] == "statement_a.txt")
                return AssistantTurn(
                    content=json.dumps({
                        "answerable": True,
                        "summary": "Graph account shows 9:00 AM statement.",
                        "findings": [{
                            "text": "Alex Mercer stated the meeting occurred at 9:00 AM near the harbor gate.",
                            "citations": [{
                                "document_id": ref["document_id"],
                                "source_name": ref["source_name"],
                                "location": ref["location"],
                                "source_version_id": ref["source_version_id"],
                            }],
                            "calculation_ids": [],
                        }],
                        "gaps": [],
                        "competing_accounts": [],
                        "proposals": [],
                    }),
                    tool_calls=(),
                )

        graph_rt = MatterToolRuntime(matter.matter_id, actor_id, WorkbenchToolBackend(bench, actor_id))
        graph_res = CaseAssistant(_GraphOnlyModel()).investigate("What did Zeta Synthetic Witness say?", graph_rt)
        assert graph_res.answerable is True
        assert len(graph_res.findings) == 1

        # 3. Unscoped list_witness_inconsistencies returns JSON-serializable contradiction with source_refs.
        incons = unscoped_rt.invoke("list_witness_inconsistencies", {}, call_id="i1")
        assert incons["count"] >= 1
        assert len(incons["source_refs"]) == 2
        json.dumps(incons)

        # 4. P1 Scope isolation: empty allowed_document_ids returns 0 graph accounts, 0 inconsistencies,
        # and default get_case_knowledge omits matter-wide purpose without raising AssistantAccessError.
        empty_scope_rt = MatterToolRuntime(
            matter.matter_id, actor_id, WorkbenchToolBackend(bench, actor_id),
            allowed_document_ids=frozenset(),
        )
        scoped_knowledge = empty_scope_rt.invoke("get_case_knowledge", {}, call_id="sk1")
        assert scoped_knowledge["purpose"] is None
        scoped_graph = empty_scope_rt.invoke("get_evidence_graph", {"entity_id": zeta["entity_id"]}, call_id="sg1")
        assert scoped_graph["found"] is False
        assert scoped_graph["neighborhood"]["records"] == []
        assert scoped_graph["neighborhood"]["scoped_to_document_ids"] is True
        assert "total_records" not in scoped_graph["neighborhood"]
        assert scoped_graph["source_refs"] == []
        scoped_incons = empty_scope_rt.invoke("list_witness_inconsistencies", {}, call_id="si1")
        assert scoped_incons["count"] == 0
        assert scoped_incons["inconsistencies"] == []

        # 4b. Partial scope (only doc_a): graph excludes doc_b account, preserves upstream account_total,
        # and excludes cross-doc inconsistency.
        partial_scope_rt = MatterToolRuntime(
            matter.matter_id, actor_id, WorkbenchToolBackend(bench, actor_id),
            allowed_document_ids=frozenset({doc_a.document_id}),
        )
        partial_graph = partial_scope_rt.invoke("get_evidence_graph", {"entity_id": zeta["entity_id"]}, call_id="pg1")
        returned_doc_ids = {
            acct["document_id"]
            for rec in partial_graph["neighborhood"]["records"]
            for acct in rec["accounts"]
        }
        assert returned_doc_ids == {doc_a.document_id}
        assert partial_graph["neighborhood"]["records"][0]["scoped_accounts_shown"] == 1
        assert partial_graph["neighborhood"]["records"][0]["account_total"] == 2
        partial_incons = partial_scope_rt.invoke("list_witness_inconsistencies", {}, call_id="pi1")
        assert partial_incons["count"] == 0


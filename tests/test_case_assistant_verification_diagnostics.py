"""Synthetic regressions for Case Assistant verification diagnostics and citation/calculation contracts."""
from __future__ import annotations

import json
import logging
from dataclasses import replace

from fastapi.testclient import TestClient
import pytest

from case_intelligence.case_assistant import (
    AssistantFinding,
    AssistantModelCall,
    AssistantTurn,
    CaseAssistant,
    _grounded_receipts,
    verify_assistant_answer,
)
from case_intelligence.case_assistant_tools import (
    AssistantToolError,
    CalculationInput,
    CalculationReceipt,
    MatterToolRuntime,
    SourceRef,
    openai_tool_schemas,
    run_calculation,
)
from case_intelligence.case_assistant_verification import index_inspected_refs
from case_intelligence.solo_runtime import (
    SoloConfig,
    build_solo_app,
    seed_solo_demo_matter,
    sync_solo_production_index,
)
from case_intelligence.workbench import create_workbench_app
from case_intelligence.workbench_assistant import WorkbenchToolBackend, _result_to_answer
from tests.test_milestone_a_workbench import _create_matter
from tests.test_review_tools import CleanScanner


def test_calculate_tool_schema_declares_explicit_source_ref_properties():
    calc_spec = next(
        entry["function"]
        for entry in openai_tool_schemas()
        if entry["function"]["name"] == "calculate"
    )
    source_refs_schema = calc_spec["parameters"]["properties"]["inputs"]["items"]["properties"]["source_refs"]
    item_schema = source_refs_schema["items"]
    assert item_schema["type"] == "object"
    assert item_schema.get("additionalProperties") is False
    assert set(item_schema.get("required") or ()) >= {"document_id", "source_name", "location"}
    props = item_schema.get("properties") or {}
    for key in ("document_id", "source_name", "location", "source_version_id"):
        assert key in props and props[key]["type"] == "string"


def test_split_verifier_and_workbench_drop_counters_and_sanitized_logging(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "meridian-diag", port=8791, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        sync_solo_production_index(app)
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        backend = WorkbenchToolBackend(bench, actor_id)
        runtime = MatterToolRuntime(matter.matter_id, actor_id, backend)

        sources = runtime.invoke("list_sources", {"limit": 50})["sources"]
        minutes = next(s for s in sources if "DEF-000002" in s["source_name"])
        read_out = runtime.invoke("read_source", {"document_id": minutes["document_id"]})
        page = read_out["pages"][0]
        valid_ref = page["source_ref"]
        assert valid_ref["document_id"] == minutes["document_id"]
        assert valid_ref["source_name"] == minutes["source_name"]
        assert valid_ref["location"] == page["location"]

        # Uninspected or mismatched location fails immediately at calculate call time with metadata only.
        with pytest.raises(AssistantToolError) as exc_info:
            runtime.invoke(
                "calculate",
                {
                    "operation": "sum",
                    "inputs": [
                        {
                            "label": "issued",
                            "value": "250000",
                            "source_refs": [
                                {
                                    "document_id": minutes["document_id"],
                                    "source_name": minutes["source_name"],
                                    "location": "Row 999",
                                }
                            ],
                        }
                    ],
                },
            )
        assert page["location"] in str(exc_info.value)
        assert "Meridian Coastal Holdings" not in str(exc_info.value)

        # Inject a manually ungrounded receipt to verify receipt drop reason counters.
        runtime._receipts["calc-ungrounded"] = CalculationReceipt(
            receipt_id="calc-ungrounded",
            operation="sum",
            expression="bogus = 999999",
            result="999999",
            unit="",
            inputs=(
                CalculationInput(
                    "bogus",
                    "999999",
                    (SourceRef(valid_ref["document_id"], valid_ref["source_name"], valid_ref["location"], valid_ref["source_version_id"]),),
                ),
            ),
        )
        runtime._receipts["calc-badref"] = CalculationReceipt(
            receipt_id="calc-badref",
            operation="sum",
            expression="missing = 10",
            result="10",
            unit="",
            inputs=(CalculationInput("missing", "10", (SourceRef("doc-missing", "missing.txt", "Page 1"),)),),
        )

        secret_marker = "SYNTHETIC_SECRET_SOURCE_TEXT_DO_NOT_LOG"
        inspected_texts = {
            (valid_ref["document_id"], valid_ref["location"], valid_ref["source_version_id"]): (
                page["text"] + f"\n{secret_marker}"
            )
        }
        raw = {
            "answerable": True,
            "summary": "Synthetic summary with 1,250,000 shares.",
            "findings": [
                {"text": "", "citations": [valid_ref], "calculation_ids": []},  # invalid_finding_shape
                {"text": "Missing citation.", "citations": [{"document_id": "nope", "source_name": "nope.txt", "location": "Page 1", "source_version_id": ""}], "calculation_ids": []},  # unresolved_source_ref
                {"text": "Dropped receipt check 999999.", "citations": [valid_ref], "calculation_ids": ["calc-ungrounded"]},  # missing_or_ungrounded_receipt
                {"text": "Unsupported number 777777 shares.", "citations": [valid_ref], "calculation_ids": []},  # unsupported_numeric_token
                {"text": "Total voting stock reached 1,250,000 shares.", "citations": [valid_ref], "calculation_ids": []},  # valid
            ],
            "gaps": [],
            "competing_accounts": [],
        }

        with caplog.at_level(logging.WARNING, logger="case_intelligence.case_assistant"):
            verified = verify_assistant_answer(
                raw, runtime, inspected_texts, (), turns_used=2, budget_exhausted=False, elapsed_ms=10,
            )

        assert verified.answerable is True
        assert len(verified.findings) == 1
        assert verified.omitted_findings == 4
        assert verified.omitted_by_reason["invalid_finding_shape"] == 1
        assert verified.omitted_by_reason["unresolved_source_ref"] == 1
        assert verified.omitted_by_reason["missing_or_ungrounded_receipt"] == 1
        assert verified.omitted_by_reason["unsupported_numeric_token"] == 1
        assert verified.receipts_dropped_by_reason["ungrounded_input_value"] == 1
        assert verified.receipts_dropped_by_reason["unresolved_source_ref"] == 1

        # Verify split Workbench projection counters when a verifier-accepted finding cannot resolve a WorkbenchCitation.
        ghost_ref = SourceRef("doc-ghost", "ghost.txt", "Page 1", "v-ghost")
        mixed_result = replace(
            verified,
            findings=(
                *verified.findings,
                AssistantFinding("Verifier-accepted finding with unprojectable citation.", (ghost_ref,), ()),
            ),
            receipts={
                **dict(verified.receipts),
                "calc-ghost": CalculationReceipt(
                    "calc-ghost", "sum", "sum(10) = 10", "10", "", (CalculationInput("x", "10", (ghost_ref,)),),
                ),
            },
        )
        ans = _result_to_answer(bench, mixed_result, backend, "fp-test")
        ca = ans.payload["case_assistant"]
        assert ca["omitted_findings"] == 5
        diag = ca["verification_diagnostics"]
        assert diag["verifier_omitted_findings"] == 4
        assert diag["verifier_omitted_by_reason"]["unsupported_numeric_token"] == 1
        assert diag["verifier_receipts_dropped"] == 2
        assert diag["workbench_omitted_findings"] == 1
        assert diag["workbench_omitted_by_reason"]["unresolved_citation_projection"] == 1
        assert diag["workbench_receipts_dropped"] == 1
        assert diag["workbench_receipts_dropped_by_reason"]["unresolved_premise_projection"] == 1

        # Sanitized logging check: no source text, document names, or raw finding prose leaked.
        assert secret_marker not in caplog.text
        assert "777777" not in caplog.text
        assert "DEF-000002" not in caplog.text
        assert "unsupported_numeric_token" in caplog.text


def test_lossless_date_and_time_grounding_preserves_strict_numeric_rejection(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "meridian-dates", port=8792, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        sync_solo_production_index(app)
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        backend = WorkbenchToolBackend(bench, actor_id)
        runtime = MatterToolRuntime(matter.matter_id, actor_id, backend)

        sources = runtime.invoke("list_sources", {"limit": 50})["sources"]
        bank = next(s for s in sources if "DEF-000005" in s["source_name"])
        read_bank = runtime.invoke("read_source", {"document_id": bank["document_id"]})
        page = read_bank["pages"][0]
        ref = page["source_ref"]
        inspected_texts = {(ref["document_id"], ref["location"], ref["source_version_id"]): page["text"]}

        raw = {
            "answerable": True,
            "summary": "Wire confirmed.",
            "findings": [
                # Faithful prose date + minute-precision time matching 2035-03-14 16:42:11 UTC -> PASS
                {"text": "On March 14, 2035 at 16:42 UTC, a $185,000 wire was sent from Terminal T-09.", "citations": [ref], "calculation_ids": []},
                # Wrong calendar day -> FAIL CLOSED
                {"text": "On March 15, 2035, a $185,000 wire was sent.", "citations": [ref], "calculation_ids": []},
                # Standalone numbers extracted from ISO date (not a matching date) -> FAIL CLOSED
                {"text": "There were 14 wires in 2035 totaling $185,000.", "citations": [ref], "calculation_ids": []},
                # Wrong minute -> FAIL CLOSED
                {"text": "At 16:43 UTC, a $185,000 wire was sent.", "citations": [ref], "calculation_ids": []},
                # Wrong second -> FAIL CLOSED
                {"text": "At 16:42:12 UTC, a $185,000 wire was sent.", "citations": [ref], "calculation_ids": []},
            ],
            "gaps": [],
            "competing_accounts": [],
        }
        verified = verify_assistant_answer(
            raw, runtime, inspected_texts, (), turns_used=1, budget_exhausted=False, elapsed_ms=5,
        )
        assert verified.answerable is True
        assert len(verified.findings) == 1
        assert "March 14, 2035" in verified.findings[0].text
        assert verified.omitted_findings == 4
        assert verified.omitted_by_reason["unsupported_numeric_token"] == 4


def test_malformed_citation_json_triggers_strict_schema_repair_turn(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "meridian-repair", port=8793, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        sync_solo_production_index(app)
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        backend = WorkbenchToolBackend(bench, actor_id)
        runtime = MatterToolRuntime(matter.matter_id, actor_id, backend)
        sources = runtime.invoke("list_sources", {"limit": 50})["sources"]
        minutes = next(s for s in sources if "DEF-000002" in s["source_name"])

        expected_tools = {
            "list_sources", "search_discovery", "read_source", "get_case_knowledge",
            "calculate", "query_table", "read_email_thread", "read_transcript_window",
            "inspect_production", "get_evidence_graph", "list_witness_inconsistencies",
            "audit_missing_references", "cross_reference_entity", "read_full_text_findings",
            "inspect_page_image", "reconcile_ledger",
            "stress_test_theory", "compare_productions", "inspect_artifact", "solve_movement", "reconcile_flows",
        }

        class _MalformedThenStrictModel:
            def __init__(self) -> None:
                self.calls: list[int] = []
                self.page_ref: dict[str, str] = {}

            def complete_turn(self, messages, *, tools):
                self.calls.append(len(tools))
                if len(self.calls) <= 2:
                    assert {schema["function"]["name"] for schema in tools} == expected_tools
                if len(self.calls) == 1:
                    return AssistantTurn(tool_calls=(AssistantModelCall("c1", "read_source", {"document_id": minutes["document_id"]}),))
                if len(self.calls) == 2:
                    payload = json.loads(messages[-1]["content"])
                    self.page_ref = payload["pages"][0]["source_ref"]
                    # Model emits JSON with string citations on a tool-enabled turn (unconstrained schema).
                    return AssistantTurn(
                        content=json.dumps({
                            "answerable": True,
                            "summary": "Meridian issued 250,000 shares.",
                            "findings": [{"text": "Meridian issued 250,000 shares on February 10, 2035.", "citations": ["DEF-000002"], "calculation_ids": []}],
                            "gaps": [],
                            "competing_accounts": [],
                        })
                    )
                # Strict-schema pass (tools=()) receives the correction prompt and emits valid object citations.
                assert tools == ()
                return AssistantTurn(
                    content=json.dumps({
                        "answerable": True,
                        "summary": "Meridian issued 250,000 shares.",
                        "findings": [{"text": "Meridian issued 250,000 shares on February 10, 2035.", "citations": [self.page_ref], "calculation_ids": []}],
                        "gaps": [],
                        "competing_accounts": [],
                        "proposals": [],
                    })
                )

        model = _MalformedThenStrictModel()
        fresh_runtime = MatterToolRuntime(matter.matter_id, actor_id, WorkbenchToolBackend(bench, actor_id))
        result = CaseAssistant(model).investigate("How many shares were issued?", fresh_runtime)
        assert model.calls == [21, 21, 0]
        assert result.answerable is True
        assert len(result.findings) == 1
        assert result.omitted_findings == 0


def test_meridian_ledger_ownership_and_wire_survive_verification_with_clickable_citations(tmp_path, monkeypatch):
    """End-to-end synthetic meridian-ledger regression: Vale 9.60%, Sable Crest 11.20%, and wire impeachment."""
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "meridian-e2e", port=8794, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        sync_solo_production_index(app)
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        probe_backend = WorkbenchToolBackend(bench, actor_id)
        probe_rt = MatterToolRuntime(matter.matter_id, actor_id, probe_backend)
        sources = {s["source_name"]: s["document_id"] for s in probe_rt.invoke("list_sources", {"limit": 50})["sources"]}

        minutes_id = next(v for k, v in sources.items() if "DEF-000002" in k)
        ledger_id = next(v for k, v in sources.items() if "DEF-000003" in k)
        bank_id = next(v for k, v in sources.items() if "DEF-000005" in k)
        email2_id = next(v for k, v in sources.items() if "DEF-000007" in k)
        holt_id = next(v for k, v in sources.items() if "DEF-000009" in k)

        # 1. Ownership walkthrough: query_table + read_source + calculate (including ASCII-hyphen Lines 1-27).
        class _OwnershipModel:
            def __init__(self) -> None:
                self.step = 0
                self.minutes_ref: dict[str, str] = {}
                self.ledger_ref: dict[str, str] = {}

            def complete_turn(self, messages, *, tools):
                self.step += 1
                if self.step == 1:
                    return AssistantTurn(tool_calls=(
                        AssistantModelCall("o1", "read_source", {"document_id": minutes_id}),
                        AssistantModelCall("o2", "query_table", {
                            "document_id": ledger_id,
                            "filters": {"party": "Dorian Vale"},
                            "aggregate_column": "shares_delta",
                            "aggregate_op": "sum",
                        }),
                        AssistantModelCall("o3", "query_table", {
                            "document_id": ledger_id,
                            "filters": {"party": "Sable Crest Partners"},
                            "aggregate_column": "shares_delta",
                            "aggregate_op": "sum",
                        }),
                    ))
                if self.step == 2:
                    tool_msgs = {m["tool_call_id"]: json.loads(m["content"]) for m in messages if m.get("role") == "tool"}
                    self.minutes_ref = dict(tool_msgs["o1"]["pages"][0]["source_ref"])
                    self.ledger_ref = dict(tool_msgs["o2"]["source_ref"])
                    # Exercise ASCII hyphen normalization on minutes location (Lines 1-27 vs Lines 1–27).
                    ascii_minutes_ref = {
                        "document_id": self.minutes_ref["document_id"],
                        "source_name": self.minutes_ref["source_name"],
                        "location": self.minutes_ref["location"].replace("\u2013", "-"),
                    }
                    return AssistantTurn(tool_calls=(
                        AssistantModelCall("o4", "calculate", {
                            "operation": "percent",
                            "inputs": [
                                {"label": "vale_post_dilution", "value": "120000", "source_refs": [self.ledger_ref]},
                                {"label": "post_dilution_outstanding", "value": "1250000", "source_refs": [ascii_minutes_ref]},
                            ],
                            "precision": 2,
                        }),
                        AssistantModelCall("o5", "calculate", {
                            "operation": "percent",
                            "inputs": [
                                {"label": "sable_post_dilution", "value": "140000", "source_refs": [self.ledger_ref]},
                                {"label": "post_dilution_outstanding", "value": "1250000", "source_refs": [ascii_minutes_ref]},
                            ],
                            "precision": 2,
                        }),
                    ))
                tool_msgs = {m["tool_call_id"]: json.loads(m["content"]) for m in messages if m.get("role") == "tool"}
                vale_rid = tool_msgs["o4"]["receipt_id"]
                sable_rid = tool_msgs["o5"]["receipt_id"]
                return AssistantTurn(content=json.dumps({
                    "answerable": True,
                    "summary": "Vale peaked at 9.60%; Sable Crest reached 11.20%.",
                    "findings": [
                        {
                            "text": "On February 18, 2035, Dorian Vale held 120,000 of 1,250,000 shares (9.60%), remaining below 10%.",
                            "citations": [self.ledger_ref, self.minutes_ref],
                            "calculation_ids": [vale_rid],
                        },
                        {
                            "text": "On February 14, 2035, Sable Crest Partners held 140,000 of 1,250,000 shares (11.20%), exceeding 10%.",
                            "citations": [self.ledger_ref, self.minutes_ref],
                            "calculation_ids": [sable_rid],
                        },
                    ],
                    "gaps": [],
                    "competing_accounts": [],
                    "proposals": [],
                }))

        own_backend = WorkbenchToolBackend(bench, actor_id)
        own_rt = MatterToolRuntime(matter.matter_id, actor_id, own_backend)
        own_res = CaseAssistant(_OwnershipModel()).investigate(
            "Did Dorian Vale or any other party ever own more than 10% of Meridian Coastal Holdings stock?",
            own_rt,
        )
        assert own_res.answerable is True
        assert own_res.omitted_findings == 0
        assert len(own_res.findings) == 2
        assert any("9.60%" in f.text for f in own_res.findings)
        assert any("11.20%" in f.text for f in own_res.findings)

        own_ans = _result_to_answer(bench, own_res, own_backend, "fp-own")
        assert own_ans.payload["answerable"] is True
        assert len(own_ans.payload["claims"]) == 2
        assert own_ans.payload["case_assistant"]["omitted_findings"] == 0
        assert own_ans.payload["case_assistant"]["verification_diagnostics"]["workbench_omitted_findings"] == 0
        receipt_vals = {r["result"] for r in own_ans.payload["case_assistant"]["receipts"]}
        assert {"9.6", "11.2"}.issubset(receipt_vals)
        for claim in own_ans.payload["claims"]:
            assert claim["citations"]
            assert all("?support=" in c["href"] for c in claim["citations"])

        # 2. Wire impeachment walkthrough: read_email_thread exposes header_span (Date/Subject) alongside body span.
        class _WireModel:
            def __init__(self) -> None:
                self.step = 0
                self.email_body_ref: dict[str, str] = {}
                self.email_header_ref: dict[str, str] = {}
                self.bank_ref: dict[str, str] = {}
                self.holt_ref: dict[str, str] = {}

            def complete_turn(self, messages, *, tools):
                self.step += 1
                if self.step == 1:
                    return AssistantTurn(tool_calls=(
                        AssistantModelCall("w1", "read_email_thread", {"document_id": email2_id}),
                        AssistantModelCall("w2", "read_source", {"document_id": bank_id}),
                        AssistantModelCall("w3", "read_source", {"document_id": holt_id}),
                    ))
                tool_msgs = {m["tool_call_id"]: json.loads(m["content"]) for m in messages if m.get("role") == "tool"}
                holt_email = next(m for m in tool_msgs["w1"]["messages"] if m["document_id"] == email2_id)
                assert "Email headers" not in holt_email["location"]
                assert holt_email.get("header_span") is not None
                self.email_body_ref = holt_email["body_spans"][0]["source_ref"]
                self.email_header_ref = holt_email["header_span"]["source_ref"]
                self.bank_ref = tool_msgs["w2"]["pages"][0]["source_ref"]
                self.holt_ref = tool_msgs["w3"]["pages"][0]["source_ref"]
                return AssistantTurn(content=json.dumps({
                    "answerable": True,
                    "summary": "Holt's April 2 interview contradicts her March 14 email and the bank log.",
                    "findings": [
                        {
                            "text": "On March 14, 2035 at 16:48 UTC, Maren Holt emailed that she pushed the $185,000 wire through from Terminal T-09 at 16:42 UTC because she could not reach Vale on Flight 418.",
                            "citations": [self.email_header_ref, self.email_body_ref],
                            "calculation_ids": [],
                        },
                        {
                            "text": "The Coastal Commercial Bank log confirms the $185,000 wire was submitted on March 14, 2035 at 16:42 UTC from Terminal T-09 using a single-terminal override.",
                            "citations": [self.bank_ref],
                            "calculation_ids": [],
                        },
                        {
                            "text": "In her April 2, 2035 interview, Maren Holt contradicted her email by claiming Vale called at 16:30 UTC to authorize the $185,000 wire.",
                            "citations": [self.holt_ref, self.email_header_ref, self.email_body_ref],
                            "calculation_ids": [],
                        },
                    ],
                    "gaps": [],
                    "competing_accounts": [],
                    "proposals": [],
                }))

        wire_backend = WorkbenchToolBackend(bench, actor_id)
        wire_rt = MatterToolRuntime(matter.matter_id, actor_id, wire_backend)
        wire_res = CaseAssistant(_WireModel()).investigate(
            "Compare the emails, bank record, and witness statements about the March 14, 2035 $185,000 wire.",
            wire_rt,
        )
        assert wire_res.answerable is True
        assert wire_res.omitted_findings == 0
        assert len(wire_res.findings) == 3

        wire_ans = _result_to_answer(bench, wire_res, wire_backend, "fp-wire")
        assert wire_ans.payload["answerable"] is True
        assert len(wire_ans.payload["claims"]) == 3
        assert wire_ans.payload["case_assistant"]["omitted_findings"] == 0
        for claim in wire_ans.payload["claims"]:
            assert claim["citations"]
            assert all("?support=" in c["href"] for c in claim["citations"])


def test_underscore_numeric_calculation_input_cannot_bypass_grounding():
    ref = SourceRef("doc-1", "synthetic_ledger.txt", "Page 1", "v1")
    ref_dict = {"document_id": "doc-1", "source_name": "synthetic_ledger.txt", "location": "Page 1", "source_version_id": "v1"}
    by_vkey, by_doc_loc = index_inspected_refs((ref,))
    inspected_texts = {("doc-1", "Page 1", "v1"): "Dorian Vale held 10 shares on February 10, 2035 and February 18, 2035."}

    # 1. Invented underscore-separated numeric input must never bypass normalized-value grounding.
    invented_receipt = run_calculation(
        "sum",
        inputs=[{"label": "invented", "value": "999_999", "source_refs": [ref_dict]}],
        receipt_id="calc-underscore",
    )
    dropped: dict[str, int] = {"empty_inputs": 0, "unresolved_source_ref": 0, "ungrounded_input_value": 0}
    grounded = _grounded_receipts(
        {"calc-underscore": invented_receipt},
        by_vkey,
        by_doc_loc,
        inspected_texts,
        dropped_by_reason=dropped,
    )
    assert grounded == {}
    assert dropped["ungrounded_input_value"] == 1

    # 2. Validated days_between ISO inputs matching prose dates remain grounded, while wrong dates fail closed.
    valid_date_receipt = run_calculation(
        "days_between",
        inputs=[
            {"label": "start", "value": "2035-02-10", "source_refs": [ref_dict]},
            {"label": "end", "value": "2035-02-18", "source_refs": [ref_dict]},
        ],
        receipt_id="calc-date-ok",
    )
    wrong_date_receipt = run_calculation(
        "days_between",
        inputs=[
            {"label": "start", "value": "2035-02-10", "source_refs": [ref_dict]},
            {"label": "end", "value": "2035-02-19", "source_refs": [ref_dict]},
        ],
        receipt_id="calc-date-bad",
    )
    date_dropped: dict[str, int] = {"empty_inputs": 0, "unresolved_source_ref": 0, "ungrounded_input_value": 0}
    date_grounded = _grounded_receipts(
        {"calc-date-ok": valid_date_receipt, "calc-date-bad": wrong_date_receipt},
        by_vkey,
        by_doc_loc,
        inspected_texts,
        dropped_by_reason=date_dropped,
    )
    assert set(date_grounded) == {"calc-date-ok"}
    assert date_dropped["ungrounded_input_value"] == 1


def test_read_email_thread_exposes_header_span_truncation_metadata(tmp_path):
    app = create_workbench_app(
        tmp_path / "runtime-header-trunc",
        auth_mode="test",
        malware_scanner=CleanScanner(),
        malware_scan_mode="extended",
    )
    recipients = ", ".join(f"counsel{i:03d}@example.test" for i in range(180))
    long_header_eml = (
        "Message-ID: <hdr-trunc-1@example.test>\r\n"
        "From: sender@example.test\r\n"
        f"To: {recipients}\r\n"
        "Date: Thu, 14 Mar 2035 16:48:00 +0000\r\n"
        "Subject: Synthetic Long Recipient List\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        "\r\n"
        "Short body text confirming receipt.\r\n"
    ).encode("utf-8")

    with TestClient(app) as client:
        slug = _create_matter(client, "Synthetic Header Truncation Matter")
        up = client.post(
            f"/matters/{slug}/uploads",
            files=[("files", ("long_header.eml", long_header_eml, "message/rfc822"))],
        )
        assert up.status_code == 200
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.get_matter(slug, actor_id)
        runtime = MatterToolRuntime(matter.matter_id, actor_id, WorkbenchToolBackend(bench, actor_id))
        sources = {s["source_name"]: s["document_id"] for s in runtime.invoke("list_sources", {"limit": 50})["sources"]}
        thread = runtime.invoke("read_email_thread", {"document_id": sources["long_header.eml"], "limit": 10})
        assert thread["header_truncated"] is True
        assert thread["body_truncated"] is False
        assert thread["truncated"] is True
        msg = thread["messages"][0]
        assert msg["truncated"] is True
        hspan = msg["header_span"]
        assert hspan is not None
        assert hspan["truncated"] is True
        assert hspan["total_chars"] > 4000
        assert hspan["omitted_chars"] == hspan["total_chars"] - 4000
        assert hspan["next_char_offset"] == 4000


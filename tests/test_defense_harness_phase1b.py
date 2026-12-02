"""Synthetic regressions for 100X Defense Harness Phase 1B."""
from __future__ import annotations

import io
import json
import pytest

from case_intelligence.case_assistant import (
    AnthropicAssistantClient,
    AssistantFinding,
    AssistantInvestigationResult,
    GeminiAssistantClient,
)
from case_intelligence.case_assistant_proposals import (
    CATEGORY_LABELS,
    CATEGORY_STORAGE,
    PROPOSAL_CATEGORIES,
    build_verified_proposals,
)
from case_intelligence.case_assistant_tools import (
    CalculationInput,
    CalculationReceipt,
    SourceRef,
    openai_tool_schemas,
)
from case_intelligence.generator_schema import ToolRequestRefused
from case_intelligence.solo_runtime import resolve_solo_generator_config
from case_intelligence.workbench_assistant import (
    assistant_client_from_generator,
    assistant_max_turns,
)


class _FakeHTTPResponse:
    def __init__(self, payload: dict[str, object]) -> None:
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None


def test_structured_trial_prep_proposals_verify_and_map_to_storage():
    assert {"discovery_demand", "witness_dossier", "element_map"} <= PROPOSAL_CATEGORIES
    assert CATEGORY_STORAGE["discovery_demand"] == ("issue", "needs_review")
    assert CATEGORY_STORAGE["witness_dossier"] == ("note", "suggested")
    assert CATEGORY_STORAGE["element_map"] == ("issue", "needs_review")
    for cat in ("discovery_demand", "witness_dossier", "element_map"):
        assert CATEGORY_LABELS[cat]

    ref = SourceRef("doc-1", "meridian_wire.pdf", "Page 2", "ver-1", "dig-1")
    receipt = CalculationReceipt(
        "calc-1",
        "reference_audit",
        "reference_audit(missing_bates_refs=2, unavailable_sources=1)",
        "3",
        "gaps",
        (CalculationInput("missing_bates_refs", "2", (ref,)),),
    )
    result = AssistantInvestigationResult(
        answerable=True,
        summary="Verified findings.",
        findings=(AssistantFinding("Two Bates pages are missing.", (ref,), ("calc-1",)),),
        omitted_findings=0,
        gaps=(),
        competing_accounts=(),
        citations=(ref,),
        receipts={"calc-1": receipt},
        trace=(),
        turns_used=2,
        elapsed_ms=10,
    )
    proposals = build_verified_proposals(
        result,
        raw_proposals=[
            {
                "category": "discovery_demand",
                "title": "Demand missing Bates DEF000011-DEF000012",
                "detail": "3 discovery gaps identified across the production.",
                "citations": [{"document_id": "doc-1", "location": "Page 2"}],
                "calculation_ids": ["calc-1"],
            },
            {
                "category": "witness_dossier",
                "title": "Cross-examination dossier: Maren Holt",
                "detail": "Chronological wire-date statement log for attorney review.",
                "citations": [{"document_id": "doc-1", "location": "Page 2"}],
            },
            {
                "category": "element_map",
                "title": "Count 1 element map: 10% ownership threshold",
                "detail": "Maps dilution calculation against charging allegation.",
                "citations": [{"document_id": "doc-1", "location": "Page 2"}],
            },
            {
                "category": "discovery_demand",
                "title": "Uncited demand must be dropped",
                "detail": "No citation attached.",
                "citations": [],
            },
        ],
    )
    categories = {p.category for p in proposals}
    assert {"discovery_demand", "witness_dossier", "element_map"} <= categories
    assert "Uncited demand must be dropped" not in {p.title for p in proposals}
    demand = next(p for p in proposals if p.category == "discovery_demand")
    assert demand.calculation_ids == ("calc-1",)


def test_anthropic_assistant_client_tool_loop_caching_and_allowlist():
    sent_requests: list[tuple[str, dict[str, str], dict[str, object]]] = []

    class _FakeOpener:
        def open(self, request, *, timeout):
            body = json.loads(request.data.decode("utf-8"))
            headers = {k.lower(): v for k, v in request.header_items()}
            sent_requests.append((request.full_url, headers, body))
            if len(sent_requests) == 1:
                return _FakeHTTPResponse({
                    "content": [
                        {"type": "text", "text": "Checking inventory."},
                        {"type": "tool_use", "id": "toolu_1", "name": "list_sources", "input": {"limit": 10}},
                    ]
                })
            return _FakeHTTPResponse({
                "content": [
                    {"type": "text", "text": json.dumps({"answerable": False, "summary": "Done."})},
                ]
            })

    client = AnthropicAssistantClient(
        "http://127.0.0.1:8790",
        "claude-sonnet-4-20250514",
        api_key="synthetic-anthropic-test-key",
        opener=_FakeOpener(),
    )
    assert client.available is True
    assert client.schema_server == "anthropic"
    assert assistant_max_turns(client) == 18
    assert assistant_client_from_generator(client) == (client, "anthropic")

    turn1 = client.complete_turn(
        [
            {"role": "system", "content": "Defense system prompt."},
            {"role": "user", "content": "Audit the production."},
        ],
        tools=openai_tool_schemas(),
    )
    assert len(turn1.tool_calls) == 1
    assert turn1.tool_calls[0].call_id == "toolu_1"
    assert turn1.tool_calls[0].name == "list_sources"
    assert turn1.tool_calls[0].arguments == {"limit": 10}

    url1, headers1, body1 = sent_requests[0]
    assert url1.endswith("/v1/messages")
    assert headers1["x-api-key"] == "synthetic-anthropic-test-key"
    assert headers1["anthropic-version"] == "2023-06-01"
    assert "authorization" not in headers1
    assert body1["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert body1["tools"][-1]["cache_control"] == {"type": "ephemeral"}

    # Tool-result grouping and final turn.
    turn2 = client.complete_turn(
        [
            {"role": "system", "content": "Defense system prompt."},
            {"role": "user", "content": "Audit the production."},
            {
                "role": "assistant",
                "content": "Checking inventory.",
                "tool_calls": [{"id": "toolu_1", "type": "function", "function": {"name": "list_sources", "arguments": '{"limit": 10}'}}],
            },
            {"role": "tool", "tool_call_id": "toolu_1", "name": "list_sources", "content": '{"sources": []}'},
        ],
        tools=(),
    )
    assert "Done." in turn2.content
    _, _, body2 = sent_requests[1]
    assert body2["messages"][-1]["role"] == "user"
    assert body2["messages"][-1]["content"][0]["type"] == "tool_result"
    assert body2["messages"][-1]["content"][0]["tool_use_id"] == "toolu_1"

    # Fail closed on non-allowlisted tool.
    with pytest.raises(ToolRequestRefused):
        client.complete_turn(
            [{"role": "user", "content": "Run shell"}],
            tools=[{"type": "function", "function": {"name": "exec_shell", "description": "bad", "parameters": {}}}],
        )


def test_gemini_assistant_client_tool_loop_strict_json_and_allowlist():
    sent_requests: list[tuple[str, dict[str, str], dict[str, object]]] = []

    class _FakeOpener:
        def open(self, request, *, timeout):
            body = json.loads(request.data.decode("utf-8"))
            headers = {k.lower(): v for k, v in request.header_items()}
            sent_requests.append((request.full_url, headers, body))
            if len(sent_requests) == 1:
                return _FakeHTTPResponse({
                    "candidates": [{
                        "content": {
                            "parts": [
                                {"functionCall": {"name": "audit_missing_references", "args": {"limit": 25}}},
                            ]
                        }
                    }]
                })
            return _FakeHTTPResponse({
                "candidates": [{
                    "content": {
                        "parts": [
                            {"text": json.dumps({"answerable": False, "summary": "Verified."})},
                        ]
                    }
                }]
            })

    with pytest.raises(ValueError):
        GeminiAssistantClient("http://127.0.0.1:8790", "../evil?key=1", opener=_FakeOpener())

    client = GeminiAssistantClient(
        "http://127.0.0.1:8790",
        "gemini-2.5-pro",
        api_key="synthetic-gemini-test-key",
        opener=_FakeOpener(),
    )
    assert client.available is True
    assert client.schema_server == "gemini"
    assert assistant_max_turns(client) == 18
    assert assistant_client_from_generator(client) == (client, "gemini")

    turn1 = client.complete_turn(
        [
            {"role": "system", "content": "Defense system prompt."},
            {"role": "user", "content": "Audit missing references."},
        ],
        tools=openai_tool_schemas(),
    )
    assert len(turn1.tool_calls) == 1
    assert turn1.tool_calls[0].name == "audit_missing_references"
    assert turn1.tool_calls[0].arguments == {"limit": 25}

    url1, headers1, body1 = sent_requests[0]
    assert url1.endswith("/v1beta/models/gemini-2.5-pro:generateContent")
    assert headers1["x-goog-api-key"] == "synthetic-gemini-test-key"
    assert "synthetic-gemini" not in url1
    assert "functionDeclarations" in body1["tools"][0]
    assert "responseMimeType" not in body1["generationConfig"]

    turn2 = client.complete_turn(
        [
            {"role": "system", "content": "Defense system prompt."},
            {"role": "user", "content": "Audit missing references."},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "g-1", "type": "function", "function": {"name": "audit_missing_references", "arguments": '{"limit": 25}'}}],
            },
            {"role": "tool", "tool_call_id": "g-1", "name": "audit_missing_references", "content": '{"missing_reference_count": 2}'},
        ],
        tools=(),
    )
    assert "Verified." in turn2.content
    _, _, body2 = sent_requests[1]
    assert body2["generationConfig"]["responseMimeType"] == "application/json"
    assert "responseSchema" in body2["generationConfig"]
    assert "additionalProperties" not in json.dumps(body2["generationConfig"]["responseSchema"])

    # Fail closed on non-allowlisted tool.
    with pytest.raises(ToolRequestRefused):
        client.complete_turn(
            [{"role": "user", "content": "Run shell"}],
            tools=[{"type": "function", "function": {"name": "exec_shell", "description": "bad", "parameters": {}}}],
        )


def test_solo_generator_config_supports_anthropic_and_gemini():
    anth = resolve_solo_generator_config(
        external_generator="anthropic",
        external_generator_model="claude-sonnet-4-20250514",
        confirm_remote_generator=True,
        environ={"ANTHROPIC_API_KEY": "synthetic-anthropic-env-key"},
    )
    assert anth is not None
    assert anth.backend == "anthropic"
    assert anth.resolved_url == "https://api.anthropic.com"
    assert anth.allowed_host == "api.anthropic.com"
    assert anth.api_key == "synthetic-anthropic-env-key"

    gem = resolve_solo_generator_config(
        external_generator="gemini",
        external_generator_model="gemini-2.5-pro",
        confirm_remote_generator=True,
        environ={"GEMINI_API_KEY": "synthetic-gemini-env-key"},
    )
    assert gem is not None
    assert gem.backend == "gemini"
    assert gem.resolved_url == "https://generativelanguage.googleapis.com"
    assert gem.allowed_host == "generativelanguage.googleapis.com"
    assert gem.api_key == "synthetic-gemini-env-key"

    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        resolve_solo_generator_config(
            external_generator="anthropic",
            external_generator_model="claude-sonnet-4-20250514",
            confirm_remote_generator=True,
            environ={},
        )
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        resolve_solo_generator_config(
            external_generator="gemini",
            external_generator_model="gemini-2.5-pro",
            confirm_remote_generator=True,
            environ={},
        )


def test_generation_matter_grant_resolution_for_anthropic_and_gemini():
    from case_intelligence.external_model_grants import model_destination
    from case_intelligence.generation_errors import GenerationApprovalRequired
    from case_intelligence.generation_matter import generation_matter_scope, require_generation_grant

    class _FakeWorkspace:
        def __init__(self, allowed: set[str]) -> None:
            self._allowed = allowed

        def model_grant_allows(self, matter_id: str, destination: str) -> bool:
            return matter_id == "m-1" and destination in self._allowed

    anth_dest = model_destination("generation", "https://api.anthropic.com", "claude-sonnet-4-20250514")
    gem_dest = model_destination("generation", "https://generativelanguage.googleapis.com", "gemini-2.5-pro")
    ws = _FakeWorkspace({anth_dest, gem_dest})

    with generation_matter_scope(ws, "m-1"):
        require_generation_grant("https://api.anthropic.com/v1/messages", "claude-sonnet-4-20250514")
        require_generation_grant("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-pro:generateContent", "")
        with pytest.raises(GenerationApprovalRequired):
            require_generation_grant("https://api.anthropic.com/v1/messages", "claude-other-model")
        with pytest.raises(GenerationApprovalRequired):
            require_generation_grant(
                "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-pro:generateContent",
                "gemini-spoofed-model",
            )
    with generation_matter_scope(ws, "m-other"):
        with pytest.raises(GenerationApprovalRequired):
            require_generation_grant("https://api.anthropic.com/v1/messages", "claude-sonnet-4-20250514")
        with pytest.raises(GenerationApprovalRequired):
            require_generation_grant("https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-pro:generateContent", "")


def test_gemini_preserves_thought_signature_through_case_assistant_loop():
    from case_intelligence.case_assistant import CaseAssistant
    from case_intelligence.case_assistant_tools import MatterToolRuntime

    sent_bodies: list[dict[str, object]] = []

    class _FakeOpener:
        def open(self, request, *, timeout):
            body = json.loads(request.data.decode("utf-8"))
            sent_bodies.append(body)
            if len(sent_bodies) == 1:
                return _FakeHTTPResponse({
                    "candidates": [{
                        "content": {
                            "parts": [{
                                "functionCall": {"name": "list_sources", "args": {"limit": 5}},
                                "thoughtSignature": "sig-gemini-3-thought-xyz",
                            }]
                        }
                    }]
                })
            return _FakeHTTPResponse({
                "candidates": [{
                    "content": {
                        "parts": [{
                            "text": json.dumps({
                                "answerable": False,
                                "summary": "No sources.",
                                "findings": [],
                                "gaps": [],
                                "competing_accounts": [],
                                "proposals": [],
                            })
                        }]
                    }
                }]
            })

    class _MinimalBackend:
        def authorize(self, matter_id, actor_id):
            return True

        def list_sources(self, matter_id, **kwargs):
            return (), 0

    client = GeminiAssistantClient("http://127.0.0.1:8790", "gemini-3-pro", opener=_FakeOpener())
    runtime = MatterToolRuntime("m-1", "actor-1", _MinimalBackend())
    CaseAssistant(client).investigate("List sources", runtime)
    assert len(sent_bodies) == 2
    model_turns = [c for c in sent_bodies[1]["contents"] if c.get("role") == "model"]
    assert len(model_turns) == 1
    assert model_turns[0]["parts"][0]["thoughtSignature"] == "sig-gemini-3-thought-xyz"


def test_cloud_generators_support_classify_source(monkeypatch):
    from case_intelligence.cloud_generators import AnthropicGenerator, GeminiGenerator
    from case_intelligence.external_model_grants import configured_model_destination
    from case_intelligence.generation import EvidenceItem, GroundedGenerationService

    # Production configured_model_destination accepts both anthropic and gemini generation backends.
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_BACKEND", "anthropic")
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_SERVER", "anthropic")
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_URL", "https://api.anthropic.com")
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_MODEL", "claude-sonnet-4-20250514")
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_EGRESS_PINS", "")
    dest_anth = configured_model_destination("generation")
    assert dest_anth is not None
    assert dest_anth.model == "claude-sonnet-4-20250514"

    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_BACKEND", "gemini")
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_SERVER", "gemini")
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_URL", "https://generativelanguage.googleapis.com")
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_MODEL", "gemini-2.5-pro")
    dest_gem = configured_model_destination("generation")
    assert dest_gem is not None
    assert dest_gem.model == "gemini-2.5-pro"

    evidence = (EvidenceItem("S1", "memo.txt", "Page 1", "Synthetic wire memo content 42.", "document", document_id="doc-1"),)
    captured_prompts: list[str] = []

    def _anth_req(url, payload, **kw):
        captured_prompts.append(payload["messages"][0]["content"])
        assert "evidence_ids" in payload["system"]
        return {
            "content": [{"type": "text", "text": json.dumps({"decision": "include", "rationale": "Matches wire memo.", "evidence_ids": ["S1"]})}]
        }

    anth = AnthropicGenerator("https://api.anthropic.com", "claude-sonnet-4-20250514", api_key="synthetic-anth-key", request_fn=_anth_req)
    anth_decision = GroundedGenerationService(anth).classify_source(
        criterion="Wire transfer", include_guidance="", exclude_guidance="", evidence=evidence,
    )
    assert anth_decision.decision == "include"
    assert anth_decision.used_evidence_ids == ("S1",)
    assert "Synthetic wire memo content 42." in captured_prompts[0]

    def _gem_req(url, payload, **kw):
        captured_prompts.append(payload["contents"][0]["parts"][0]["text"])
        assert "evidence_ids" in payload["systemInstruction"]["parts"][0]["text"]
        return {
            "candidates": [{"content": {"parts": [{"text": json.dumps({"decision": "not_identified", "rationale": "No match.", "evidence_ids": []})}]}}]
        }

    gem = GeminiGenerator("https://generativelanguage.googleapis.com", "gemini-2.5-pro", api_key="synthetic-gem-key", request_fn=_gem_req)
    gem_decision = GroundedGenerationService(gem).classify_source(
        criterion="Wire transfer", include_guidance="", exclude_guidance="", evidence=evidence,
    )
    assert gem_decision.decision == "not_identified"
    assert "Synthetic wire memo content 42." in captured_prompts[1]

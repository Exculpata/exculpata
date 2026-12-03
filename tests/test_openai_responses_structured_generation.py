"""Synthetic regressions for OpenAI Responses structured generation, probing, availability, and focused reports."""
from __future__ import annotations

import io
import json
import logging
import urllib.error

import pytest

from case_intelligence import claim_evaluation
from case_intelligence.generation import (
    EvidenceItem,
    GenerationSchemaRejected,
    GroundedGenerationService,
    OpenAICompatibleGenerator,
)
from case_intelligence.generator_schema import (
    PROBE_MARKER,
    ToolRequestRefused,
    probe_schema_enforcement,
    refuse_tool_request,
    schema_chat_request,
)
from case_intelligence.question_output_policy import question_outcome
from case_intelligence.report_compilation import (
    CompilationMaterial,
    CompilationProblem,
    compile_report,
)


class _StaticBytesResponse:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit=-1):
        return self._raw[:limit] if limit >= 0 else self._raw


def _response_bytes(payload: dict[str, object]) -> _StaticBytesResponse:
    return _StaticBytesResponse(json.dumps(payload).encode("utf-8"))


class _TunnelRefusedOpener:
    def open(self, request, timeout=None):
        raise urllib.error.URLError(
            OSError("Tunnel connection failed: 503 Service Unavailable (proxy-sentinel.example)")
        )


class _ResponsesOnlyOpener:
    """Rejects /v1/chat/completions with HTTP 404 and serves stateless /v1/responses + /v1/models."""

    def __init__(
        self,
        *,
        model: str = "gpt-6.1-sol",
        list_models: list[dict[str, object]] | None = None,
        single_model_status: int = 200,
        answer_override: dict[str, object] | None = None,
        response_status: str = "completed",
        incomplete_details: dict[str, object] | None = None,
    ) -> None:
        self.model = model
        self.list_models = list_models if list_models is not None else [{"id": model}]
        self.single_model_status = single_model_status
        self.answer_override = answer_override
        self.response_status = response_status
        self.incomplete_details = incomplete_details
        self.requests: list[tuple[str, str, dict[str, object]]] = []

    def open(self, request, timeout=None):
        method = request.get_method()
        url = request.full_url
        body = json.loads(request.data.decode("utf-8")) if request.data else {}
        self.requests.append((method, url, body))
        if method == "GET" and url.endswith("/v1/models"):
            return _response_bytes({"data": self.list_models})
        if method == "GET" and f"/v1/models/{self.model}" in url:
            if self.single_model_status == 200:
                return _response_bytes({"id": self.model, "object": "model"})
            raise urllib.error.HTTPError(url, self.single_model_status, "Not Found", None, io.BytesIO(b""))
        if url.endswith("/v1/chat/completions"):
            raise urllib.error.HTTPError(url, 404, "Responses only", None, io.BytesIO(b""))
        if url.endswith("/v1/responses"):
            assert body.get("store") is False
            assert "tools" not in body
            fmt = (body.get("text") or {}).get("format") or {}
            assert fmt.get("type") == "json_schema" and fmt.get("strict") is True
            name = fmt.get("name", "")
            if name == "exculpata_schema_probe":
                content: object = {"marker": PROBE_MARKER}
            elif name == "case_answer":
                content = self.answer_override or {
                    "answerable": True,
                    "claims": [
                        {
                            "text": "On 2035-02-18, Dorian Vale held 120,000 of 1,250,000 shares.",
                            "evidence_ids": ["S1"],
                        }
                    ],
                    "limitation": None,
                    "missing_information": "",
                }
            elif name == "source_review_decision":
                content = {
                    "decision": "include",
                    "rationale": "On 2035-02-18, Dorian Vale held 120,000 of 1,250,000 shares.",
                    "evidence_ids": ["S1"],
                }
            else:
                content = {
                    "questions": [
                        {"text": "How many shares did Dorian Vale hold on 2035-02-18?", "evidence_ids": ["S1"]},
                        {"text": "What was the total outstanding share count on 2035-02-18?", "evidence_ids": ["S1"]},
                        {"text": "Did Dorian Vale cross the 10% threshold on 2035-02-18?", "evidence_ids": ["S1"]},
                    ]
                }
            payload: dict[str, object] = {
                "id": "resp_synth_1",
                "status": self.response_status,
                "output": [
                    {
                        "id": "msg_1",
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": json.dumps(content)}],
                    }
                ],
                "usage": {"input_tokens": 50, "output_tokens": 25},
            }
            if self.incomplete_details is not None:
                payload["incomplete_details"] = self.incomplete_details
            return _response_bytes(payload)
        raise urllib.error.HTTPError(url, 404, "Unknown route", None, io.BytesIO(b""))


def test_refuse_tool_request_blocks_store_true_and_responses_tool_items():
    with pytest.raises(ToolRequestRefused):
        refuse_tool_request({"model": "gpt-6.1-sol", "store": True, "input": []})
    with pytest.raises(ToolRequestRefused):
        refuse_tool_request({
            "model": "gpt-6.1-sol",
            "store": False,
            "input": [{"type": "function_call", "call_id": "c1", "name": "read_source", "arguments": "{}"}],
        })


def test_schema_probe_uses_stateless_responses_api_on_api_openai_com(monkeypatch):
    monkeypatch.delenv("CASE_INTELLIGENCE_OPENAI_ASSISTANT_API", raising=False)
    path, body = schema_chat_request(
        "openai",
        model="gpt-6.1-sol",
        schema={"type": "object", "additionalProperties": False, "required": ["marker"], "properties": {"marker": {"type": "string", "const": PROBE_MARKER}}},
        prompt="Return marker",
        name="exculpata_schema_probe",
        max_tokens=4160,
        endpoint="https://api.openai.com",
    )
    assert path == "/v1/responses"
    assert body["store"] is False
    assert body["text"]["format"]["type"] == "json_schema"
    assert "response_format" not in body

    seen_urls: list[str] = []

    def fake_transport(url, payload, headers):
        seen_urls.append(url)
        assert url == "https://api.openai.com/v1/responses"
        assert payload["store"] is False
        return {
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": json.dumps({"marker": PROBE_MARKER})}],
                }
            ]
        }

    result = probe_schema_enforcement(
        "https://api.openai.com",
        "openai",
        "gpt-6.1-sol",
        transport=fake_transport,
    )
    assert result.status == "verified"
    assert seen_urls == ["https://api.openai.com/v1/responses"]


def test_responses_structured_generation_and_focused_report_compilation(monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS", "127.0.0.1")
    monkeypatch.setenv("CASE_INTELLIGENCE_OPENAI_ASSISTANT_API", "responses")
    opener = _ResponsesOnlyOpener(model="gpt-6.1-sol")
    client = OpenAICompatibleGenerator(
        "http://127.0.0.1:8799",
        "gpt-6.1-sol",
        opener=opener,
        schema_server="openai",
        schema_mode="verified",
    )
    svc = GroundedGenerationService(client)
    evidence = (
        EvidenceItem(
            "S1",
            "DEF-000003_shareholder_ledger.csv",
            "Page 1",
            "On 2035-02-18, Dorian Vale held 120,000 of 1,250,000 shares.",
        ),
    )

    # 1. Grounded answer + classify_source + draft_questions all use /v1/responses cleanly.
    answer = svc.answer("How many shares did Dorian Vale hold on 2035-02-18?", evidence)
    assert answer.answerable is True
    assert len(answer.claims) == 1

    review = client.classify_source(
        criterion="Share ownership",
        include_guidance="Includes share count.",
        exclude_guidance="",
        evidence=evidence,
    )
    assert review["decision"] == "include"

    drafted = client.draft_questions(purpose="discovery", topic="Ownership", evidence=evidence)
    assert drafted["attempts"]

    # 2. Focused multi-item report compilation succeeds over /v1/responses without hitting /v1/chat/completions.
    c1 = {
        "kind": "source",
        "document_id": "1" * 32,
        "source_version_id": "a" * 32,
        "support_token": "b" * 40,
        "source_name": "DEF-000003_shareholder_ledger.csv",
        "location": "Page 1",
        "excerpt": "On 2035-02-18, Dorian Vale held 120,000 of 1,250,000 shares.",
    }
    c2 = {
        "kind": "source",
        "document_id": "2" * 32,
        "source_version_id": "c" * 32,
        "support_token": "d" * 40,
        "source_name": "DEF-000002_board_minutes.txt",
        "location": "Lines 1–27",
        "excerpt": "Effective February 10, 2035, Meridian issued 250,000 shares, raising total to 1,250,000.",
    }
    m1 = CompilationMaterial(
        material_id="mat-1",
        origin="research",
        title="Vale share total",
        text="On 2035-02-18, Dorian Vale held 120,000 of 1,250,000 shares.",
        citations=(c1,),
        review_status="verified",
        revision="rev-1",
    )
    m2 = CompilationMaterial(
        material_id="mat-2",
        origin="research",
        title="Board issuance",
        text="Effective February 10, 2035, Meridian issued 250,000 shares.",
        citations=(c2,),
        review_status="verified",
        revision="rev-2",
    )
    draft = compile_report("topic", topic="Dorian Vale ownership", materials=(m1, m2), generator=svc)
    assert draft.sections
    request_urls = [url for _, url, _ in opener.requests]
    assert not any([url.endswith("/v1/chat/completions") for url in request_urls])
    assert any([url.endswith("/v1/responses") for url in request_urls])

    # 3. Local Draft 2020-12 schema rejection still fails closed on /v1/responses.
    bad_opener = _ResponsesOnlyOpener(
        model="gpt-6.1-sol",
        answer_override={
            "answerable": True,
            "claims": [{"text": "X" * 900, "evidence_ids": ["S1"]}],
            "limitation": None,
            "missing_information": "",
        },
    )
    bad_client = OpenAICompatibleGenerator(
        "http://127.0.0.1:8799",
        "gpt-6.1-sol",
        opener=bad_opener,
        schema_server="openai",
        schema_mode="verified",
    )
    with pytest.raises(GenerationSchemaRejected):
        bad_client.generate(question="Check shares?", evidence=evidence)


def test_availability_single_model_fallback_and_sanitized_report_guard_diagnostics(monkeypatch, caplog):
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS", "127.0.0.1")
    monkeypatch.setenv("CASE_INTELLIGENCE_OPENAI_ASSISTANT_API", "responses")

    # 1. In Responses mode, if /v1/models omits the alias, GET /v1/models/{model} verifies exact availability.
    alias_opener = _ResponsesOnlyOpener(model="gpt-6.1-sol", list_models=[{"id": "other-model"}], single_model_status=200)
    alias_client = OpenAICompatibleGenerator(
        "http://127.0.0.1:8799",
        "gpt-6.1-sol",
        opener=alias_opener,
        schema_server="openai",
        schema_mode="verified",
    )
    assert alias_client.available is True
    alias_urls = [url for _, url, _ in alias_opener.requests]
    assert any([url.endswith("/v1/models/gpt-6.1-sol") for url in alias_urls])

    # 2. If single-model lookup returns 404, availability fails closed as model_unavailable.
    missing_opener = _ResponsesOnlyOpener(model="gpt-6.1-sol", list_models=[{"id": "other-model"}], single_model_status=404)
    missing_client = OpenAICompatibleGenerator(
        "http://127.0.0.1:8799",
        "gpt-6.1-sol",
        opener=missing_opener,
        schema_server="openai",
        schema_mode="verified",
    )
    assert missing_client.available is False
    assert missing_client._last_availability_diagnostic is not None
    assert missing_client._last_availability_diagnostic.category == "model_unavailable"

    # 3. Tunnel refusal on availability check records closed-vocabulary detail_code and surfaces in compile_report.
    tunnel_client = OpenAICompatibleGenerator(
        "http://127.0.0.1:8799",
        "gpt-6.1-sol",
        opener=_TunnelRefusedOpener(),
        schema_server="openai",
        schema_mode="verified",
    )
    svc = GroundedGenerationService(tunnel_client)
    c1 = {
        "kind": "source",
        "document_id": "1" * 32,
        "source_version_id": "a" * 32,
        "support_token": "b" * 40,
        "source_name": "synthetic.txt",
        "location": "Line 1",
        "excerpt": "Synthetic record one.",
    }
    c2 = {**c1, "document_id": "2" * 32, "support_token": "c" * 40, "excerpt": "Synthetic record two."}
    m1 = CompilationMaterial("m1", "research", "One", "Synthetic record one.", (c1,), "verified", "r1")
    m2 = CompilationMaterial("m2", "research", "Two", "Synthetic record two.", (c2,), "verified", "r2")

    with caplog.at_level(logging.WARNING, logger="case_intelligence.generation"):
        with pytest.raises(CompilationProblem) as exc_info:
            compile_report("topic", topic="Synthetic topic", materials=(m1, m2), generator=svc)

    msg = str(exc_info.value)
    assert "Topic relevance could not be checked" in msg
    assert "Diagnostic:" in msg
    assert "tunnel_rejected" in msg
    assert "proxy-sentinel.example" not in msg
    assert "proxy-sentinel.example" not in caplog.text
    assert "detail=tunnel_rejected" in caplog.text


def test_responses_incomplete_question_draft_preserves_incomplete_outcome(monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS", "127.0.0.1")
    monkeypatch.setenv("CASE_INTELLIGENCE_OPENAI_ASSISTANT_API", "responses")
    opener = _ResponsesOnlyOpener(
        model="gpt-6.1-sol",
        response_status="incomplete",
        incomplete_details={"reason": "max_output_tokens"},
    )
    client = OpenAICompatibleGenerator(
        "http://127.0.0.1:8799",
        "gpt-6.1-sol",
        opener=opener,
        schema_server="openai",
        schema_mode="verified",
    )
    evidence = (
        EvidenceItem(
            "S1",
            "DEF-000003_shareholder_ledger.csv",
            "Page 1",
            "On 2035-02-18, Dorian Vale held 120,000 of 1,250,000 shares.",
        ),
    )

    drafted = client.draft_questions(purpose="discovery", topic="Ownership", evidence=evidence)
    assert drafted["calls"]
    assert drafted["calls"][0]["finish_reason"] == "length"

    outcome = question_outcome(drafted, evidence)
    assert outcome["generation_complete"] is False
    assert outcome["status"] == "generation_incomplete"
    assert "incomplete_model_response" in outcome["problems"]
    assert outcome["shown_questions"] > 0


def test_claim_evaluation_capture_reads_responses_max_output_tokens(monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS", "127.0.0.1")
    monkeypatch.setenv("CASE_INTELLIGENCE_OPENAI_ASSISTANT_API", "responses")
    opener = _ResponsesOnlyOpener(
        model="gpt-6.1-sol",
        answer_override={
            "answerable": False,
            "claims": [],
            "limitation": "Insufficient grounded evidence.",
            "missing_information": "Additional records required.",
        },
    )
    client = OpenAICompatibleGenerator(
        "http://127.0.0.1:8799",
        "gpt-6.1-sol",
        opener=opener,
        schema_server="openai",
        schema_mode="verified",
    )
    generator = claim_evaluation.model_records("portable", generator_exercised=False)["components"][0]
    runtime = {
        "runtime_name": "synthetic-openai-responses",
        "runtime_version": "1.0",
        "accelerator": "none",
        "accelerator_memory_gib": 0,
        "driver": "none",
        "model_artifact_sha256": "a" * 64,
        "offline_readiness": "not_exercised",
        "offline_evidence_sha256": None,
        "upstream_model_id": generator["model_id"],
        "upstream_revision": generator["revision"],
        "license": generator["license"],
    }

    def snapshot():
        return {"method": "api_model_id_snapshots", "model": client.model, "artifact_sha256": None}

    receipt = claim_evaluation.capture(
        client,
        profile="portable",
        runtime=runtime,
        repetitions=1,
        identity_check=snapshot,
    )
    assert receipt["results"]
    for row in receipt["results"]:
        assert row["request_settings"] == {
            "thinking": True,
            "output_tokens": 1200,
            "reasoning_tokens": 4096,
        }


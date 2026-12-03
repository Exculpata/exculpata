"""Synthetic regressions for OpenAI Responses tool calling and provider continuation state (#644)."""
from __future__ import annotations

import json

import pytest

from case_intelligence.case_assistant import (
    AnthropicAssistantClient,
    GeminiAssistantClient,
    OpenAIAssistantClient,
    openai_tool_schemas,
    validate_assistant_tool_payload,
)
from case_intelligence.case_assistant_responses import OpenAIResponsesAssistantClient
from case_intelligence.external_model_grants import model_destination
from case_intelligence.generation import OpenAICompatibleGenerator
from case_intelligence.generation_errors import GenerationApprovalRequired
from case_intelligence.generation_matter import generation_matter_scope, require_generation_grant
from case_intelligence.generator_schema import ToolRequestRefused, openai_assistant_api
from case_intelligence.workbench_assistant import assistant_client_from_generator


class _StaticResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit=-1):
        return self._payload[:limit] if limit >= 0 else self._payload


class _RecordingOpener:
    def __init__(self, responses: list[dict[str, object]]) -> None:
        self._responses = list(responses)
        self.requests: list[tuple[str, dict[str, object]]] = []

    def open(self, request, timeout=None):
        body = json.loads(request.data.decode("utf-8")) if request.data else {}
        self.requests.append((request.full_url, body))
        return _StaticResponse(json.dumps(self._responses.pop(0)).encode("utf-8"))


class _FakeGrantWorkspace:
    def __init__(self, allowed) -> None:
        self._allowed = allowed

    def model_grant_allows(self, matter_id, destination) -> bool:
        return matter_id == "matter-1" and destination == self._allowed


def test_openai_assistant_api_selection_and_local_server_isolation(monkeypatch):
    monkeypatch.delenv("CASE_INTELLIGENCE_OPENAI_ASSISTANT_API", raising=False)
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS", "api.openai.com,127.0.0.1")

    assert openai_assistant_api("openai", "gpt-6.1-sol", endpoint="https://api.openai.com") == "responses"
    assert openai_assistant_api("openai", "gpt-4o", endpoint="https://api.openai.com") == "responses"
    assert openai_assistant_api("openai", "custom-model", endpoint="https://compat.example.test") == "chat_completions"
    assert openai_assistant_api("openai", "gpt-6.1-sol", endpoint="https://compat.example.test") == "chat_completions"
    assert openai_assistant_api("openai", "gpt-6.1-sol", endpoint="https://compat.example.test", api_override="responses") == "responses"

    for local_server in ("vllm", "llamacpp", "lmstudio"):
        assert openai_assistant_api(local_server, "gpt-6.1-sol", endpoint="https://api.openai.com") == "chat_completions"

    assert openai_assistant_api("openai", "gpt-6.1-sol", endpoint="https://api.openai.com", api_override="chat_completions") == "chat_completions"
    with pytest.raises(ValueError, match="Unsupported CASE_INTELLIGENCE_OPENAI_ASSISTANT_API"):
        openai_assistant_api("openai", "gpt-6.1-sol", api_override="unknown_dialect")

    hosted_gen = OpenAICompatibleGenerator(
        "https://api.openai.com", "gpt-6.1-sol", schema_mode="skip", schema_server="openai",
    )
    adapter, style = assistant_client_from_generator(hosted_gen)
    assert isinstance(adapter, OpenAIResponsesAssistantClient)
    assert style == "openai"

    vllm_gen = OpenAICompatibleGenerator(
        "http://127.0.0.1:8000", "synthetic-local-model", schema_mode="skip", schema_server="vllm",
    )
    local_adapter, local_style = assistant_client_from_generator(vllm_gen)
    assert isinstance(local_adapter, OpenAIAssistantClient)
    assert local_style == "openai"


def test_openai_responses_stateless_tool_loop_preserves_reasoning_and_call_id(monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS", "127.0.0.1")
    opener = _RecordingOpener([
        {
            "id": "resp_turn_1",
            "output": [
                {
                    "id": "rs_01",
                    "type": "reasoning",
                    "summary": [],
                    "encrypted_content": "enc_synthetic_reasoning_blob",
                },
                {
                    "id": "fc_item_999",
                    "type": "function_call",
                    "call_id": "call_abc_123",
                    "name": "list_sources",
                    "arguments": '{"limit": 10}',
                },
            ],
        },
        {
            "id": "resp_turn_2",
            "output": [
                {
                    "id": "msg_02",
                    "type": "message",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps({
                                "answerable": True,
                                "summary": "Synthetic ledger reviewed.",
                                "findings": [],
                                "gaps": [],
                                "competing_accounts": [],
                                "proposals": [],
                            }),
                        }
                    ],
                }
            ],
        },
    ])

    client = OpenAIResponsesAssistantClient(
        "http://127.0.0.1:8790",
        "gpt-6.1-sol",
        api_key="synthetic-openai-test-key",
        opener=opener,
        prompt_cache_key="matter-1",
    )
    tools = openai_tool_schemas()

    turn1 = client.complete_turn(
        [{"role": "system", "content": "Cite every source."}, {"role": "user", "content": "List sources."}],
        tools=tools,
    )
    assert len(turn1.tool_calls) == 1
    assert turn1.tool_calls[0].call_id == "call_abc_123"
    assert turn1.tool_calls[0].name == "list_sources"
    assert turn1.tool_calls[0].arguments == {"limit": 10}
    assert turn1.provider_state is not None
    assert turn1.provider_state["provider"] == "openai_responses"

    url1, body1 = opener.requests[0]
    assert url1 == "http://127.0.0.1:8790/v1/responses"
    assert body1["store"] is False
    assert body1["include"] == ["reasoning.encrypted_content"]
    assert body1["instructions"] == "Cite every source."
    assert body1["prompt_cache_key"] == "matter-1"
    assert body1["tool_choice"] == "auto"
    assert "response_format" not in body1
    assert all(
        t["type"] == "function" and t.get("strict") is False and "name" in t and "function" not in t
        for t in body1["tools"]
    )
    search_tool = [t for t in body1["tools"] if t["name"] == "search_discovery"][0]
    assert "document_ids" not in (search_tool["parameters"].get("required") or ())

    # Turn 2: final structured turn with preserved reasoning + function_call + function_call_output keyed by call_id.
    messages_turn2 = [
        {"role": "system", "content": "Cite every source."},
        {"role": "user", "content": "List sources."},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "call_abc_123", "type": "function", "function": {"name": "list_sources", "arguments": {"limit": 10}}}],
            "_provider_state": dict(turn1.provider_state),
        },
        {"role": "tool", "tool_call_id": "call_abc_123", "name": "list_sources", "content": '{"sources":[]}'},
    ]
    turn2 = client.complete_turn(messages_turn2, tools=())
    assert not turn2.tool_calls
    assert "Synthetic ledger reviewed." in turn2.content

    url2, body2 = opener.requests[1]
    assert url2 == "http://127.0.0.1:8790/v1/responses"
    assert body2["store"] is False
    assert "response_format" not in body2
    assert body2["text"]["format"]["type"] == "json_schema"
    assert body2["text"]["format"]["strict"] is True
    assert any(item.get("type") == "reasoning" and item.get("encrypted_content") == "enc_synthetic_reasoning_blob" for item in body2["input"])
    fc_outputs = [item for item in body2["input"] if item.get("type") == "function_call_output"]
    assert len(fc_outputs) == 1
    assert fc_outputs[0]["call_id"] == "call_abc_123"


def test_validate_assistant_tool_payload_blocks_provider_tools_and_stored_state():
    with pytest.raises(ToolRequestRefused, match="Provider-stored"):
        validate_assistant_tool_payload({"model": "gpt-6.1-sol", "store": True, "input": []})

    with pytest.raises(ToolRequestRefused, match="Non-allowlisted"):
        validate_assistant_tool_payload({"model": "gpt-6.1-sol", "tools": [{"type": "web_search"}]})

    with pytest.raises(ToolRequestRefused, match="Non-allowlisted"):
        validate_assistant_tool_payload({
            "model": "gpt-6.1-sol",
            "input": [{"type": "function_call", "call_id": "c1", "name": "shell_exec", "arguments": "{}"}],
        })


def test_responses_endpoint_enforces_per_matter_generation_grant():
    approved_dest = model_destination("generation", "https://api.openai.com", "gpt-6.1-sol")

    with generation_matter_scope(_FakeGrantWorkspace(approved_dest), "matter-1"):
        require_generation_grant("https://api.openai.com/v1/responses", "gpt-6.1-sol")
        with pytest.raises(GenerationApprovalRequired):
            require_generation_grant("https://api.openai.com/v1/responses", "other-model")


def test_anthropic_and_gemini_preserve_native_continuation_state(monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS", "127.0.0.1")

    # Anthropic: preserve thinking + parallel tool_use blocks verbatim and group tool_result by tool_use_id.
    anth_opener = _RecordingOpener([
        {
            "content": [
                {"type": "thinking", "thinking": "synthetic thought", "signature": "sig_anth_1"},
                {"type": "tool_use", "id": "tu_1", "name": "list_sources", "input": {}},
                {"type": "tool_use", "id": "tu_2", "name": "get_case_knowledge", "input": {}},
            ]
        },
        {"content": [{"type": "text", "text": '{"answerable":true,"summary":"ok","findings":[],"gaps":[],"competing_accounts":[]}'}]},
    ])
    anth = AnthropicAssistantClient("http://127.0.0.1:8790", "claude-sonnet-4-5", api_key="synthetic-anthropic-test-key", opener=anth_opener)
    t1 = anth.complete_turn([{"role": "user", "content": "Check"}], tools=openai_tool_schemas())
    assert [c.call_id for c in t1.tool_calls] == ["tu_1", "tu_2"]
    anth.complete_turn(
        [
            {"role": "user", "content": "Check"},
            {"role": "assistant", "content": "", "tool_calls": [], "_provider_state": dict(t1.provider_state or {})},
            {"role": "tool", "tool_call_id": "tu_1", "name": "list_sources", "content": "{}"},
            {"role": "tool", "tool_call_id": "tu_2", "name": "get_case_knowledge", "content": "{}"},
            {"role": "user", "content": "Summarize now."},
        ],
        tools=(),
    )
    sent_msgs = anth_opener.requests[1][1]["messages"]
    assert sent_msgs[1]["content"][0]["type"] == "thinking"
    assert [b["tool_use_id"] for b in sent_msgs[2]["content"]] == ["tu_1", "tu_2"]

    # Gemini: preserve parts order, thoughtSignature, and functionCall/functionResponse IDs.
    gem_opener = _RecordingOpener([
        {
            "candidates": [{
                "content": {
                    "role": "model",
                    "parts": [
                        {"thought": True, "text": "synthetic reasoning"},
                        {"functionCall": {"id": "gem_id_1", "name": "list_sources", "args": {}}, "thoughtSignature": "sig_g1"},
                        {"functionCall": {"id": "gem_id_2", "name": "get_case_knowledge", "args": {}}, "thoughtSignature": "sig_g2"},
                    ],
                }
            }]
        },
        {"candidates": [{"content": {"role": "model", "parts": [{"text": '{"answerable":true,"summary":"ok","findings":[],"gaps":[],"competing_accounts":[]}'}]}}]},
    ])
    gem = GeminiAssistantClient("http://127.0.0.1:8790", "gemini-2.5-pro", api_key="synthetic-gemini-test-key", opener=gem_opener)
    gt1 = gem.complete_turn([{"role": "user", "content": "Check"}], tools=openai_tool_schemas())
    assert [c.call_id for c in gt1.tool_calls] == ["gem_id_1", "gem_id_2"]
    gem.complete_turn(
        [
            {"role": "user", "content": "Check"},
            {"role": "assistant", "content": "", "tool_calls": [], "_provider_state": dict(gt1.provider_state or {})},
            {"role": "tool", "tool_call_id": "gem_id_1", "name": "list_sources", "content": "{}"},
            {"role": "tool", "tool_call_id": "gem_id_2", "name": "get_case_knowledge", "content": "{}"},
        ],
        tools=(),
    )
    sent_contents = gem_opener.requests[1][1]["contents"]
    assert sent_contents[1]["parts"][0] == {"thought": True, "text": "synthetic reasoning"}
    assert sent_contents[1]["parts"][1]["thoughtSignature"] == "sig_g1"
    assert [p["functionResponse"]["id"] for p in sent_contents[2]["parts"]] == ["gem_id_1", "gem_id_2"]

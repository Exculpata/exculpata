"""Stateless OpenAI Responses API tool-calling adapter for the Case Assistant."""
from __future__ import annotations

import json
from typing import Mapping, Sequence

from .generation import DEFAULT_TIMEOUT_SECONDS, _bounded_assistant_request, _validate_endpoint
from .generation_matter import _evaluation_request_options
from .generation_errors import GenerationUnavailable, GeneratorFailureDiagnostic
from .generator_schema import ToolRequestRefused, openai_responses_text_format, openai_wire_dialect


def _parse_json_args(raw: object) -> dict[str, object]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                return loaded
        except json.JSONDecodeError:
            pass
    return {}


def _responses_tools(tools: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Convert canonical tool declarations to flat Responses function tool objects."""
    converted: list[dict[str, object]] = []
    for entry in tools:
        func = entry.get("function") if isinstance(entry, Mapping) else None
        if not isinstance(func, Mapping):
            raise ToolRequestRefused("Tool list must be a sequence of allowlisted tool specs.")
        converted.append({
            "type": "function",
            "name": str(func.get("name") or ""),
            "description": str(func.get("description") or ""),
            "parameters": dict(func.get("parameters") or {"type": "object", "properties": {}}),
            "strict": False,
        })
    return converted


def _serialize_responses_input(
    messages: Sequence[Mapping[str, object]],
) -> tuple[str, list[dict[str, object]]]:
    """Build (instructions, input_items) while preserving opaque Responses output items."""
    instructions: list[str] = []
    items: list[dict[str, object]] = []
    for msg in messages:
        role = str(msg.get("role") or "").strip().casefold()
        if role == "system":
            text = str(msg.get("content") or "").strip()
            if text:
                instructions.append(text)
            continue
        if role == "tool":
            call_id = str(msg.get("tool_call_id") or "").strip()
            items.append({
                "type": "function_call_output",
                "call_id": call_id,
                "output": str(msg.get("content") or ""),
            })
            image_att = msg.get("_image_attachment")
            if isinstance(image_att, Mapping) and image_att.get("base64"):
                media_type = str(image_att.get("media_type") or "image/png")
                b64 = str(image_att.get("base64") or "")
                label = str(image_att.get("label") or "Inspected original page image.")
                items.append({
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": label},
                        {"type": "input_image", "image_url": f"data:{media_type};base64,{b64}"},
                    ],
                })
            continue
        if role == "assistant":
            state = msg.get("_provider_state")
            if (
                isinstance(state, Mapping)
                and state.get("provider") == "openai_responses"
                and isinstance(state.get("output"), list)
                and state["output"]
            ):
                for raw_item in state["output"]:
                    if isinstance(raw_item, Mapping):
                        items.append(dict(raw_item))
                continue
            text = str(msg.get("content") or "")
            if text:
                items.append({
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": text}],
                })
            for call in (msg.get("tool_calls") or ()):
                if not isinstance(call, Mapping):
                    continue
                func = call.get("function") if isinstance(call.get("function"), Mapping) else {}
                raw_args = func.get("arguments")
                str_args = raw_args if isinstance(raw_args, str) else json.dumps(
                    dict(raw_args) if isinstance(raw_args, Mapping) else {}
                )
                items.append({
                    "type": "function_call",
                    "call_id": str(call.get("id") or ""),
                    "name": str(func.get("name") or ""),
                    "arguments": str_args,
                })
            continue
        items.append({"role": "user", "content": str(msg.get("content") or "")})
    return "\n\n".join(instructions), items


class OpenAIResponsesAssistantClient:
    """Stateless OpenAI Responses API adapter routed through the generator egress boundary."""

    available = True

    def __init__(
        self,
        endpoint: str,
        model: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        api_key: str = "",
        opener=None,
        schema_server: str = "openai",
        prompt_cache_key: str = "",
    ) -> None:
        self.endpoint = _validate_endpoint(endpoint)
        self.model = model.strip()
        if not self.model or len(self.model) > 200:
            raise ValueError("assistant model is not configured")
        self.timeout = min(max(float(timeout), 1.0), 300.0)
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._opener = opener
        self.schema_server = openai_wire_dialect(schema_server).server
        self.prompt_cache_key = prompt_cache_key.strip()[:64]

    def complete_turn(
        self,
        messages: Sequence[Mapping[str, object]],
        *,
        tools: Sequence[Mapping[str, object]],
    ):
        from .case_assistant import (
            ASSISTANT_FINAL_SCHEMA,
            AssistantModelCall,
            AssistantTurn,
            validate_assistant_tool_payload,
        )

        instructions, input_items = _serialize_responses_input(messages)
        payload: dict[str, object] = {
            "model": self.model,
            "input": input_items,
            "store": False,
            "include": ["reasoning.encrypted_content"],
        }
        if instructions:
            payload["instructions"] = instructions
        if self.prompt_cache_key:
            payload["prompt_cache_key"] = self.prompt_cache_key
        if tools:
            payload["tools"] = _responses_tools(tools)
            payload["tool_choice"] = "auto"
        else:
            payload["text"] = openai_responses_text_format(
                "case_assistant_answer", ASSISTANT_FINAL_SCHEMA, server=self.schema_server,
            )

        response = _bounded_assistant_request(
            f"{self.endpoint}/v1/responses",
            payload, timeout=self.timeout, payload_validator=validate_assistant_tool_payload,
            headers=self._headers, opener=self._opener,
            **_evaluation_request_options(self),
        )
        raw_output = response.get("output")
        if not isinstance(raw_output, list):
            raise GenerationUnavailable(
                "The assistant service returned an invalid response.",
                diagnostic=GeneratorFailureDiagnostic(category="response_validation"),
            )

        text_chunks: list[str] = []
        calls: list[AssistantModelCall] = []
        preserved_output: list[dict[str, object]] = []
        for idx, item in enumerate(raw_output, 1):
            if not isinstance(item, Mapping):
                continue
            item_type = str(item.get("type") or "").strip()
            if item_type in {"reasoning", "message", "function_call"}:
                preserved_output.append(dict(item))
            if item_type == "function_call":
                call_id = str(item.get("call_id") or "").strip()
                if not call_id:
                    raise GenerationUnavailable(
                        "The assistant service returned a function call without call_id.",
                        diagnostic=GeneratorFailureDiagnostic(category="response_validation"),
                    )
                calls.append(AssistantModelCall(
                    call_id,
                    str(item.get("name") or ""),
                    _parse_json_args(item.get("arguments")),
                ))
            elif item_type == "message":
                content_blocks = item.get("content")
                if isinstance(content_blocks, list):
                    for block in content_blocks:
                        if isinstance(block, Mapping) and block.get("type") in {"output_text", "text"}:
                            chunk = str(block.get("text") or "")
                            if chunk:
                                text_chunks.append(chunk)

        if not text_chunks and isinstance(response.get("output_text"), str) and response["output_text"]:
            text_chunks.append(response["output_text"])

        provider_state = (
            {"provider": "openai_responses", "output": preserved_output}
            if preserved_output
            else None
        )
        return AssistantTurn(
            content="\n".join(c for c in text_chunks if c),
            tool_calls=tuple(calls),
            provider_state=provider_state,
        )

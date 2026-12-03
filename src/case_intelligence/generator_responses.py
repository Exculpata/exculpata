"""Stateless OpenAI Responses API structured-generation request/response helpers."""
from __future__ import annotations

from typing import Callable, Mapping, Sequence

from .generation_errors import GenerationUnavailable, GeneratorFailureDiagnostic
from .generator_schema import (
    openai_assistant_api,
    openai_response_format,
    openai_responses_text_format,
    openai_wire_dialect,
)


def uses_openai_responses(server: str, model: str, endpoint: str) -> bool:
    """Return True when the configured OpenAI server/endpoint selects the Responses API."""
    return openai_assistant_api(server, model, endpoint=endpoint) == "responses"


def build_responses_request(
    model: str,
    messages: Sequence[Mapping[str, object]],
    *,
    schema_name: str,
    schema: Mapping[str, object],
    server: str,
    max_output_tokens: int,
) -> dict[str, object]:
    """Build a stateless, tool-free POST /v1/responses payload with strict text.format schema."""
    instructions: list[str] = []
    input_items: list[dict[str, object]] = []
    for msg in messages:
        role = str(msg.get("role") or "user").strip().casefold()
        content = str(msg.get("content") or "")
        if role == "system":
            if content.strip():
                instructions.append(content.strip())
            continue
        input_items.append({"role": role if role in {"user", "assistant", "developer"} else "user", "content": content})
    payload: dict[str, object] = {
        "model": model,
        "input": input_items,
        "store": False,
        "max_output_tokens": int(max_output_tokens),
        "text": openai_responses_text_format(schema_name, schema, server=server),
    }
    if instructions:
        payload["instructions"] = "\n\n".join(instructions)
    return payload


def extract_responses_text(response: Mapping[str, object]) -> str | None:
    """Extract concatenated assistant output_text from a Responses API JSON payload."""
    output = response.get("output")
    if isinstance(output, list):
        chunks: list[str] = []
        for item in output:
            if not isinstance(item, Mapping) or item.get("type") != "message":
                continue
            for block in item.get("content") or ():
                if isinstance(block, Mapping) and block.get("type") in {"output_text", "text"} and block.get("text"):
                    chunks.append(str(block["text"]))
        if chunks:
            return "\n".join(chunks)
    if isinstance(response.get("output_text"), str) and response["output_text"]:
        return response["output_text"]
    return None


def parse_responses_message(
    response: Mapping[str, object],
    *,
    parse_content: Callable[[object], Mapping[str, object]],
) -> Mapping[str, object]:
    """Parse structured JSON content from a Responses API payload or fail closed."""
    text = extract_responses_text(response)
    if text is None:
        raise GenerationUnavailable(
            "The answer service returned an invalid response.",
            diagnostic=GeneratorFailureDiagnostic(category="response_validation"),
        )
    return parse_content(text)


def responses_assistant_message(response: Mapping[str, object]) -> dict[str, object]:
    """Return a chat-shaped assistant message dict from a Responses API payload for question drafting."""
    text = extract_responses_text(response)
    if text is None:
        raise GenerationUnavailable(
            "The answer service returned an invalid response.",
            diagnostic=GeneratorFailureDiagnostic(category="response_validation"),
        )
    return {"role": "assistant", "content": text}


def responses_finish_reason(response: Mapping[str, object]) -> str:
    """Map OpenAI Responses status and incomplete_details to a normalized finish_reason."""
    status = str(response.get("status") or "").strip().casefold()
    if not status or status == "completed":
        return "stop"
    if status == "incomplete":
        details = response.get("incomplete_details")
        reason = str(details.get("reason") or "").strip().casefold() if isinstance(details, Mapping) else ""
        if reason == "max_output_tokens":
            return "length"
        if reason == "content_filter":
            return "content_filter"
        return reason or "incomplete"
    return status


def build_openai_structured_request(
    *,
    endpoint: str,
    model: str,
    schema_server: str,
    messages: Sequence[Mapping[str, object]],
    schema_name: str,
    schema: Mapping[str, object],
    max_tokens: int,
    thinking: bool,
    temperature: float,
) -> tuple[str, dict[str, object]]:
    """Return (url, payload) for either OpenAI Responses or Chat Completions structured calls."""
    if uses_openai_responses(schema_server, model, endpoint):
        return (
            f"{endpoint}/v1/responses",
            build_responses_request(
                model,
                messages,
                schema_name=schema_name,
                schema=schema,
                server=schema_server,
                max_output_tokens=max_tokens,
            ),
        )
    dialect = openai_wire_dialect(schema_server)
    request: dict[str, object] = {
        "model": model,
        dialect.token_limit_field: max_tokens,
        "messages": list(messages),
        "response_format": openai_response_format(schema_name, schema, server=schema_server),
    }
    if dialect.send_temperature:
        request["temperature"] = temperature
    if dialect.send_chat_template_kwargs:
        request["chat_template_kwargs"] = {"enable_thinking": thinking}
    return f"{endpoint}/v1/chat/completions", request

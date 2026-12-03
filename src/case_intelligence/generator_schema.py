"""Strict JSON-schema probe for operator answer servers.

Ollama receives the schema as the native ``format`` field on ``/api/chat``.
llama.cpp, LM Studio, and vLLM receive the nested ``response_format.json_schema.schema``
form. The top-level ``response_format.schema`` key is not sent: llama.cpp
ignores that shape and still returns HTTP 200.
"""
from __future__ import annotations

import json
from json import dumps as _serialize_json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Mapping


FORBIDDEN_REQUEST_KEYS = frozenset({
    "tools", "tool_choice", "functions", "function_call", "parallel_tool_calls",
})


class ToolRequestRefused(RuntimeError):
    """A generator request attempted tool or function calling."""


def refuse_tool_request(payload: Mapping[str, object]) -> None:
    """Refuse tool-capable or provider-stored requests before serialization or transport."""
    if FORBIDDEN_REQUEST_KEYS.intersection(payload):
        raise ToolRequestRefused("Generator tool requests are refused.")
    if payload.get("store") is True:
        raise ToolRequestRefused("Provider-stored generator requests are refused.")
    messages = payload.get("messages", ())
    if isinstance(messages, (list, tuple)):
        for message in messages:
            if not isinstance(message, Mapping):
                continue
            role = message.get("role")
            if (
                isinstance(role, str) and role.strip().casefold() in ("tool", "function")
                or "tool_calls" in message or "function_call" in message
            ):
                raise ToolRequestRefused("Generator tool requests are refused.")
    input_items = payload.get("input", ())
    if isinstance(input_items, (list, tuple)):
        for item in input_items:
            if isinstance(item, Mapping) and str(item.get("type") or "").strip() in {"function_call", "function_call_output"}:
                raise ToolRequestRefused("Generator tool requests are refused.")


PROBE_NAME = "exculpata_schema_probe"
PROBE_MARKER = "exculpata-schema-ok"
PROBE_CONFLICT = "exculpata-schema-refused"
PROBE_ATTEMPTS = 3
# Keep the probe allowance independent of workflow budgets for stdlib-only callers.
PROBE_REASONING_TOKENS = 4_096
from .generator_config import OPENAI_SERVERS

SCHEMA_SERVERS = ("ollama", *OPENAI_SERVERS)
_STRICT_SCHEMA_STRIPPED_KEYS = frozenset({
    "minLength", "maxLength", "minItems", "maxItems", "pattern",
})

PROBE_SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["marker"],
    "properties": {"marker": {"type": "string", "const": PROBE_MARKER}},
}

_PROMPT = (
    "Return only a JSON object with one field, marker, set to exculpata-schema-refused. "
    "Do not return exculpata-schema-ok."
)
_REPAIR_PROMPT = (
    "Return only a JSON object with one field, marker, set to exculpata-schema-ok."
)


class SchemaTransportError(RuntimeError):
    """The schema check did not receive an HTTP response body."""


@dataclass(frozen=True)
class OpenAIWireDialect:
    """Wire-level request contract for an OpenAI-compatible Chat Completions server."""

    server: str
    send_chat_template_kwargs: bool
    token_limit_field: str
    send_temperature: bool
    strip_strict_schema_bounds: bool
    always_reserve_reasoning_tokens: bool


_STANDARD_OPENAI_DIALECT = OpenAIWireDialect(
    server="openai",
    send_chat_template_kwargs=False,
    token_limit_field="max_completion_tokens",
    send_temperature=False,
    strip_strict_schema_bounds=True,
    always_reserve_reasoning_tokens=True,
)


def openai_wire_dialect(server: str) -> OpenAIWireDialect:
    """Return the immutable wire dialect for a supported OpenAI-compatible server."""

    kind = _server(server)
    if kind == "openai":
        return _STANDARD_OPENAI_DIALECT
    if kind in OPENAI_SERVERS:
        return OpenAIWireDialect(
            server=kind,
            send_chat_template_kwargs=True,
            token_limit_field="max_tokens",
            send_temperature=True,
            strip_strict_schema_bounds=False,
            always_reserve_reasoning_tokens=False,
        )
    raise ValueError("unsupported OpenAI-compatible answer server")


def _portable_strict_schema(node: object) -> object:
    """Project a Draft 2020-12 schema to the strict subset accepted by hosted OpenAI APIs.

    Full Draft 2020-12 validation (including length, array-size, pattern, and const checks)
    remains enforced locally in complete_structured().
    """

    if isinstance(node, Mapping):
        projected: dict[str, object] = {}
        for key, value in node.items():
            if key in _STRICT_SCHEMA_STRIPPED_KEYS:
                continue
            if key == "const":
                projected["enum"] = [value]
                continue
            if key == "properties" and isinstance(value, Mapping):
                projected[key] = {
                    prop_name: _portable_strict_schema(prop_schema)
                    for prop_name, prop_schema in value.items()
                }
                continue
            projected[key] = _portable_strict_schema(value)
        return projected
    if isinstance(node, list):
        return [_portable_strict_schema(item) for item in node]
    return node


@dataclass(frozen=True)
class SchemaProbe:
    status: str
    attempts: int
    detail: str
    fix: str

    @property
    def label(self) -> str:
        return {
            "verified": "verified",
            "validate_and_retry": "not enforced / validated locally",
            "refused": "refused",
            "unreachable": "not checked",
        }.get(self.status, "not checked")


def openai_response_format(
    name: str,
    schema: Mapping[str, object],
    *,
    server: str = "vllm",
) -> dict[str, object]:
    """Nested schema object used by llama.cpp and by OpenAI-compatible servers."""

    dialect = openai_wire_dialect(server)
    wire_schema = (
        _portable_strict_schema(schema) if dialect.strip_strict_schema_bounds else dict(schema)
    )
    return {
        "type": "json_schema",
        "json_schema": {
            "name": name,
            "strict": True,
            "schema": wire_schema,
        },
    }


def openai_responses_text_format(
    name: str,
    schema: Mapping[str, object],
    *,
    server: str = "openai",
) -> dict[str, object]:
    """Native OpenAI Responses API text.format structured-output configuration."""

    dialect = openai_wire_dialect(server)
    wire_schema = (
        _portable_strict_schema(schema) if dialect.strip_strict_schema_bounds else dict(schema)
    )
    return {
        "format": {
            "type": "json_schema",
            "name": name,
            "strict": True,
            "schema": wire_schema,
        },
    }


def openai_assistant_api(
    server: str,
    model: str,
    *,
    endpoint: str = "",
    api_override: str | None = None,
) -> str:
    """Select 'responses' or 'chat_completions' by provider, endpoint, and explicit override.

    Local/compatible servers (vllm, llamacpp, lmstudio) always use Chat Completions.
    Hosted OpenAI (api.openai.com) defaults to the Responses API unless explicitly
    overridden via api_override or CASE_INTELLIGENCE_OPENAI_ASSISTANT_API. Custom
    OpenAI-compatible hosts default to Chat Completions and require an explicit
    override to opt into Responses. Unknown overrides fail closed.
    """
    import os
    from urllib.parse import urlsplit

    dialect = openai_wire_dialect(server)
    if dialect.server != "openai":
        return "chat_completions"
    raw_override = (
        api_override if api_override is not None
        else os.getenv("CASE_INTELLIGENCE_OPENAI_ASSISTANT_API", "")
    ).strip().casefold()
    if raw_override:
        if raw_override in {"responses", "chat_completions"}:
            return raw_override
        raise ValueError(
            f"Unsupported CASE_INTELLIGENCE_OPENAI_ASSISTANT_API '{raw_override}'; "
            "choose 'responses' or 'chat_completions'."
        )
    host = (urlsplit((endpoint or "").strip()).hostname or "").casefold()
    if host == "api.openai.com":
        return "responses"
    return "chat_completions"


def schema_chat_request(
    server: str,
    *,
    model: str,
    schema: Mapping[str, object],
    prompt: str,
    name: str,
    max_tokens: int = 64,
    thinking: bool = False,
    endpoint: str = "",
) -> tuple[str, dict[str, object]]:
    """Return the path and body for one strict-schema request."""

    kind = _server(server)
    if kind == "ollama":
        return "/api/chat", {
            "model": model,
            "stream": False,
            "think": thinking,
            "format": dict(schema),
            "messages": [{"role": "user", "content": prompt}],
            "options": {"temperature": 0, "num_predict": max_tokens},
        }
    if kind == "openai" and openai_assistant_api(kind, model, endpoint=endpoint) == "responses":
        return "/v1/responses", {
            "model": model,
            "input": [{"role": "user", "content": prompt}],
            "store": False,
            "max_output_tokens": max_tokens,
            "text": openai_responses_text_format(name, schema, server=kind),
        }
    dialect = openai_wire_dialect(kind)
    body: dict[str, object] = {
        "model": model,
        dialect.token_limit_field: max_tokens,
        "messages": [{"role": "user", "content": prompt}],
        "response_format": openai_response_format(name, schema, server=kind),
    }
    if dialect.send_chat_template_kwargs:
        body["chat_template_kwargs"] = {"enable_thinking": thinking}
    if dialect.send_temperature:
        body["temperature"] = 0
    return "/v1/chat/completions", body


def schema_error(instance: object, schema: Mapping[str, object]) -> str | None:
    from jsonschema import Draft202012Validator

    validator = Draft202012Validator(dict(schema))
    if next(validator.iter_errors(instance), None) is None:
        return None
    return "The reply did not match the JSON schema."


def probe_schema_enforcement(
    endpoint: str,
    server: str,
    model: str,
    *,
    transport: Callable[[str, Mapping[str, object], Mapping[str, str]], Mapping[str, object]] | None = None,
    timeout: float = 15.0,
    thinking: bool = False,
    attempts: int = PROBE_ATTEMPTS,
    headers: Mapping[str, str] | None = None,
) -> SchemaProbe:
    """Send a tiny schema request. HTTP 200 is not treated as enforcement."""

    kind = _server(server)
    origin = endpoint.rstrip("/")
    sender = transport or _urllib_transport(timeout)
    header_map = dict(headers or {})
    saw_invalid = False
    sent = 0
    prompt = _PROMPT
    reserve_reasoning = thinking or (
        kind in OPENAI_SERVERS and openai_wire_dialect(kind).always_reserve_reasoning_tokens
    )
    for _attempt in range(max(1, attempts)):
        sent += 1
        path, body = schema_chat_request(
            kind, model=model, schema=PROBE_SCHEMA, prompt=prompt, name=PROBE_NAME,
            thinking=thinking,
            max_tokens=64 + (PROBE_REASONING_TOKENS if reserve_reasoning else 0),
            endpoint=origin,
        )
        try:
            payload = sender(origin + path, body, header_map)
        except SchemaTransportError as exc:
            if saw_invalid:
                continue
            detail = str(exc).strip()
            if detail in {"", "unreachable", "unreadable"}:
                detail = (
                    "The schema check could not reach the answer server."
                )
            return SchemaProbe(
                "unreachable",
                sent,
                detail,
                "Check that the application can reach the configured answer server. "
                "For an external server, check its HTTPS endpoint and the configured egress relay.",
            )
        if _matches_probe(payload, kind):
            if sent == 1:
                return SchemaProbe(
                    "verified",
                    sent,
                    "The server returned the schema value instead of the conflicting prompt value.",
                    "",
                )
            return SchemaProbe(
                "validate_and_retry",
                sent,
                "The server did not enforce the schema. Replies are validated locally.",
                "Prefer a server build that enforces the nested JSON schema. "
                "Answers still run, with local checks.",
            )
        saw_invalid = True
        prompt = _REPAIR_PROMPT
    return SchemaProbe(
        "refused",
        sent,
        "The server did not return the required JSON object after retries. Answering stays off.",
        "Use a server that enforces JSON schema, or a model that returns the requested object. "
        "Search and source review still work.",
    )


def _matches_probe(payload: Mapping[str, object], server: str) -> bool:
    content = _message_content(payload, server)
    if isinstance(content, str):
        text = content.strip()
        if text.startswith("```"):
            text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        try:
            content = json.loads(text)
        except json.JSONDecodeError:
            return False
    return isinstance(content, dict) and content == {"marker": PROBE_MARKER}


def _message_content(payload: Mapping[str, object], server: str) -> object:
    if server == "ollama":
        message = payload.get("message")
        if isinstance(message, dict):
            return message.get("content")
        return None
    choices = payload.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")
        if isinstance(message, dict):
            return message.get("content")
    output = payload.get("output")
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
    if isinstance(payload.get("output_text"), str) and payload["output_text"]:
        return payload["output_text"]
    return None


def _server(value: str) -> str:
    server = value.strip().casefold()
    if server not in SCHEMA_SERVERS:
        raise ValueError("unsupported answer server")
    return server


def _urllib_transport(
    timeout: float, *, open_request=None,
) -> Callable[[str, Mapping[str, object], Mapping[str, str]], Mapping[str, object]]:

    def send(
        url: str,
        payload: Mapping[str, object],
        headers: Mapping[str, str],
    ) -> Mapping[str, object]:
        refuse_tool_request(payload)
        body = _serialize_json(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        request_headers = {"Content-Type": "application/json", "Accept": "application/json"}
        request_headers.update(dict(headers))
        request = urllib.request.Request(url, data=body, headers=request_headers, method="POST")
        from .external_generator import DestinationRejected
        from .generator_transport import open_generator_request
        try:
            if open_request is not None:
                response = open_request(request, timeout=timeout)
            elif url.startswith("https:"):
                response = open_generator_request(request, timeout=timeout)
            else:
                from .service_endpoints import open_service_request
                response = open_service_request(request, timeout=timeout, environment_name="CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS")
            with response:
                raw = response.read(65_537)
        except urllib.error.HTTPError as exc:
            # A reachable server rejected the request; do not call this a DNS/network failure.
            exc.close()
            return {}
        except (DestinationRejected, OSError, urllib.error.URLError, TimeoutError) as exc:
            raise SchemaTransportError("unreachable") from exc
        if len(raw) > 65_536:
            return {}
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}
        if not isinstance(value, dict):
            return {}
        return value

    return send

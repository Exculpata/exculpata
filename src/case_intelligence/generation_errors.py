"""Generator failures distinguish runtime availability from rejected model output."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import logging
import re
import ssl
from typing import Mapping
import urllib.error

_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")
_REQUEST_ID_HEADERS = ("x-request-id", "openai-request-id", "request-id")
_GENERATOR_LOG = logging.getLogger("case_intelligence.generation")

_CATEGORY_LABELS: Mapping[str, str] = {
    "auth": "authentication or project access failed",
    "model_unavailable": "configured model is unavailable",
    "payload_rejected": "request payload or schema was rejected",
    "rate_limited": "provider rate limit or quota exceeded",
    "gateway_transport": "provider gateway or network transport error",
    "response_validation": "provider response failed validation",
}
_DETAIL_CODES = frozenset({
    "",
    "timeout",
    "tunnel_rejected",
    "tls_error",
    "destination_rejected",
    "network_error",
    "schema_refused",
    "model_not_listed",
    "oversized_response",
})


def sanitize_request_id(headers: Mapping[str, str] | None) -> str:
    """Extract an ASCII-safe provider request ID from response headers without reading bodies."""
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return ""
    for name in _REQUEST_ID_HEADERS:
        raw = getter(name)
        if isinstance(raw, str):
            candidate = raw.strip()
            if _SAFE_REQUEST_ID.fullmatch(candidate):
                return candidate
    return ""


def classify_http_status(status_code: int) -> str:
    """Map an upstream HTTP status code to a fixed, sanitized failure category."""
    if status_code in (401, 403):
        return "auth"
    if status_code == 404:
        return "model_unavailable"
    if status_code in (400, 413, 415, 422):
        return "payload_rejected"
    if status_code == 429:
        return "rate_limited"
    return "gateway_transport"


def classify_transport_error(exc: BaseException) -> str:
    """Map a transport/egress exception to a fixed closed-vocabulary detail code without leaking raw text."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if type(cur).__name__ == "DestinationRejected":
            return "destination_rejected"
        if isinstance(cur, TimeoutError):
            return "timeout"
        if isinstance(cur, ssl.SSLError):
            return "tls_error"
        reason = getattr(cur, "reason", None)
        if isinstance(reason, BaseException):
            cur = reason
            continue
        msg = str(cur).casefold()
        if "tunnel connection failed" in msg:
            return "tunnel_rejected"
        if "timed out" in msg:
            return "timeout"
        cur = getattr(cur, "__cause__", None) or getattr(cur, "__context__", None)
    return "network_error"


@dataclass(frozen=True)
class GeneratorFailureDiagnostic:
    """Sanitized failure classification containing only status, category, safe detail code, and safe request ID."""

    category: str
    status_code: int | None = None
    request_id: str = ""
    detail_code: str = ""

    def __post_init__(self) -> None:
        if self.category not in _CATEGORY_LABELS:
            object.__setattr__(self, "category", "gateway_transport")
        if self.status_code is not None and not (100 <= int(self.status_code) <= 599):
            object.__setattr__(self, "status_code", None)
        if self.request_id and not _SAFE_REQUEST_ID.fullmatch(self.request_id):
            object.__setattr__(self, "request_id", "")
        if self.detail_code not in _DETAIL_CODES:
            object.__setattr__(self, "detail_code", "")

    def summary(self) -> str:
        label = _CATEGORY_LABELS[self.category]
        if self.detail_code:
            label = f"{label} ({self.detail_code})"
        parts = [label]
        if self.status_code is not None:
            parts.append(f"HTTP {self.status_code}")
        if self.request_id:
            parts.append(f"request {self.request_id}")
        return "Diagnostic: " + ", ".join(parts)


_AVAILABILITY_DIAGNOSTIC_SINK: ContextVar[list[GeneratorFailureDiagnostic] | None] = ContextVar(
    "generator_availability_diagnostic_sink", default=None
)


@contextmanager
def capture_availability_diagnostics():
    sink: list[GeneratorFailureDiagnostic] = []
    token = _AVAILABILITY_DIAGNOSTIC_SINK.set(sink)
    try:
        yield sink
    finally:
        _AVAILABILITY_DIAGNOSTIC_SINK.reset(token)


def record_availability_diagnostic(diagnostic: GeneratorFailureDiagnostic) -> None:
    sink = _AVAILABILITY_DIAGNOSTIC_SINK.get()
    if sink is not None:
        sink.append(diagnostic)


def log_generator_diagnostic(operation: str, diagnostic: GeneratorFailureDiagnostic) -> None:
    _GENERATOR_LOG.warning(
        "Generator %s failed: category=%s detail=%s status=%s request_id=%s",
        operation,
        diagnostic.category,
        diagnostic.detail_code or "-",
        diagnostic.status_code if diagnostic.status_code is not None else "-",
        diagnostic.request_id or "-",
    )


def http_error_diagnostic(exc: urllib.error.HTTPError) -> GeneratorFailureDiagnostic:
    status = int(exc.code) if isinstance(getattr(exc, "code", None), int) else None
    category = classify_http_status(status) if status is not None else "gateway_transport"
    request_id = sanitize_request_id(getattr(exc, "headers", None))
    return GeneratorFailureDiagnostic(category=category, status_code=status, request_id=request_id)


def fail_generator_request(
    message: str,
    *,
    category: str = "gateway_transport",
    http_error: urllib.error.HTTPError | None = None,
    detail_code: str = "",
    transport_error: BaseException | None = None,
) -> GenerationUnavailable:
    resolved_detail = detail_code or (classify_transport_error(transport_error) if transport_error is not None else "")
    diagnostic = (
        http_error_diagnostic(http_error)
        if http_error is not None
        else GeneratorFailureDiagnostic(category=category, detail_code=resolved_detail)
    )
    log_generator_diagnostic("request", diagnostic)
    return GenerationUnavailable(message, diagnostic=diagnostic)


def note_availability_failure(
    *,
    category: str = "gateway_transport",
    http_error: urllib.error.HTTPError | None = None,
    detail_code: str = "",
    transport_error: BaseException | None = None,
    log: bool = True,
) -> dict[str, object]:
    resolved_detail = detail_code or (classify_transport_error(transport_error) if transport_error is not None else "")
    diagnostic = (
        http_error_diagnostic(http_error)
        if http_error is not None
        else GeneratorFailureDiagnostic(category=category, detail_code=resolved_detail)
    )
    if log:
        log_generator_diagnostic("availability", diagnostic)
    record_availability_diagnostic(diagnostic)
    return {}


class GenerationUnavailable(RuntimeError):
    """The configured local generator cannot currently answer."""

    def __init__(self, message: str = "", *, diagnostic: GeneratorFailureDiagnostic | None = None) -> None:
        super().__init__(message)
        self.diagnostic = diagnostic


class GenerationApprovalRequired(GenerationUnavailable):
    """The active matter lacks a grant for the external model request."""


class GenerationSchemaRejected(GenerationUnavailable):
    """A parsed object failed local validation; only explicit evaluation retains it."""

    def __init__(self, payload, *, diagnostic: GeneratorFailureDiagnostic | None = None):
        super().__init__(
            "The reply did not match the JSON schema. Answering is unavailable for this request.",
            diagnostic=diagnostic or GeneratorFailureDiagnostic(category="response_validation"),
        )
        self.payload = payload


class GenerationInvalidContent(GenerationUnavailable):
    """The service returned text that is not a structured model answer."""

    def __init__(self, message: str = "", *, diagnostic: GeneratorFailureDiagnostic | None = None) -> None:
        super().__init__(
            message,
            diagnostic=diagnostic or GeneratorFailureDiagnostic(category="response_validation"),
        )


class GenerationRejected(RuntimeError):
    """The generated response could not pass independent support checks."""


class GenerationGroundingRejected(GenerationRejected):
    """The response was well formed, but no generated claim was supportable."""

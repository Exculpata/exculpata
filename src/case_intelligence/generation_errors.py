"""Generator failures distinguish runtime availability from rejected model output."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Mapping

_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")
_REQUEST_ID_HEADERS = ("x-request-id", "openai-request-id", "request-id")

_CATEGORY_LABELS: Mapping[str, str] = {
    "auth": "authentication or project access failed",
    "model_unavailable": "configured model is unavailable",
    "payload_rejected": "request payload or schema was rejected",
    "rate_limited": "provider rate limit or quota exceeded",
    "gateway_transport": "provider gateway or network transport error",
    "response_validation": "provider response failed validation",
}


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


@dataclass(frozen=True)
class GeneratorFailureDiagnostic:
    """Sanitized failure classification containing only status, category, and safe request ID."""

    category: str
    status_code: int | None = None
    request_id: str = ""

    def __post_init__(self) -> None:
        if self.category not in _CATEGORY_LABELS:
            object.__setattr__(self, "category", "gateway_transport")
        if self.status_code is not None and not (100 <= int(self.status_code) <= 599):
            object.__setattr__(self, "status_code", None)
        if self.request_id and not _SAFE_REQUEST_ID.fullmatch(self.request_id):
            object.__setattr__(self, "request_id", "")

    def summary(self) -> str:
        parts = [_CATEGORY_LABELS[self.category]]
        if self.status_code is not None:
            parts.append(f"HTTP {self.status_code}")
        if self.request_id:
            parts.append(f"request {self.request_id}")
        return "Diagnostic: " + ", ".join(parts)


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

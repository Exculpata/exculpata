"""Configuration handles for native cloud API backends (Anthropic, Gemini) routed through CaseAssistant."""
from __future__ import annotations

from .generation_errors import GenerationUnavailable
from .generator_config import validate_generator_url

DEFAULT_CLOUD_TIMEOUT_SECONDS = 60.0


class AnthropicGenerator:
    """Configuration handle for Anthropic Messages API routed through the Case Assistant loop."""

    available = True
    schema_server = "anthropic"

    def __init__(
        self,
        endpoint: str,
        model: str,
        *,
        timeout: float = DEFAULT_CLOUD_TIMEOUT_SECONDS,
        api_key: str = "",
        opener: object | None = None,
        question_profile: object | None = None,
    ) -> None:
        self.endpoint = validate_generator_url(endpoint)
        self.model = model.strip()
        if not self.model or len(self.model) > 200:
            raise ValueError("generator model role is not configured")
        self.timeout = min(max(float(timeout), 1.0), 300.0)
        self._headers = {"x-api-key": api_key} if api_key else {}
        self._opener = opener
        self.question_profile = question_profile
        self.schema_mode = "native"

    def generate(self, *_args, **_kwargs):
        raise GenerationUnavailable("Anthropic models run through the Case Assistant tool loop.")


class GeminiGenerator:
    """Configuration handle for Google Gemini API routed through the Case Assistant loop."""

    available = True
    schema_server = "gemini"

    def __init__(
        self,
        endpoint: str,
        model: str,
        *,
        timeout: float = DEFAULT_CLOUD_TIMEOUT_SECONDS,
        api_key: str = "",
        opener: object | None = None,
        question_profile: object | None = None,
    ) -> None:
        self.endpoint = validate_generator_url(endpoint)
        self.model = model.strip()
        if not self.model or len(self.model) > 200:
            raise ValueError("generator model role is not configured")
        self.timeout = min(max(float(timeout), 1.0), 300.0)
        self._headers = {"x-goog-api-key": api_key} if api_key else {}
        self._opener = opener
        self.question_profile = question_profile
        self.schema_mode = "native"

    def generate(self, *_args, **_kwargs):
        raise GenerationUnavailable("Gemini models run through the Case Assistant tool loop.")

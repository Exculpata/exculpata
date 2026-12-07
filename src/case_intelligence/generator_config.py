"""Offline generator configuration shared by installer and deployed app settings."""
from __future__ import annotations

import ipaddress
import os
from urllib.parse import urlsplit

from .oidc_network_policy import issuer_pins, validated_https_url


OPENAI_SERVERS = ("llamacpp", "lmstudio", "vllm", "openai")
ANTHROPIC_SERVERS = ("anthropic",)
GEMINI_SERVERS = ("gemini",)
CLOUD_API_SERVERS = ("openai", "anthropic", "gemini")
SOLO_LOOPBACK_ENV = "CASE_INTELLIGENCE_SOLO_LOCAL_LOOPBACK"
_IPV4_LOOPBACK = ipaddress.IPv4Address((127 << 24) | 1)
HTTPS_REQUIRED = (
    "External answer servers require HTTPS. Only the bundled generator on port 8000 permits HTTP. "
    "Host loopback servers cannot be reached by the containerized app; use a reachable HTTPS server."
)


def generator_literal(key, value):
    if "GENERATOR" in key and "$" in str(value):
        raise ValueError("Generator values cannot contain $; write resolved literals for Compose.")


def bundled_generator(url):
    parsed = urlsplit(url)
    return (parsed.scheme == "http" and parsed.hostname == "generator" and parsed.port == 8000
            and parsed.username is None and parsed.password is None
            and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment and "\\" not in url
            and not any(ord(c) <= 32 for c in url))


def solo_loopback_generator(url, environment=None):
    """Allow plain HTTP to explicit IPv4 loopback + port ONLY when native Solo opted in."""
    env = os.environ if environment is None else environment
    if str(env.get(SOLO_LOOPBACK_ENV, "")).strip() != "1":
        return False
    value = str(url or "").strip()
    if not value or "\\" in value or any(ord(c) <= 32 for c in value):
        return False
    try:
        parsed = urlsplit(value)
        address = ipaddress.ip_address(parsed.hostname or "")
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "http"
        and address == _IPV4_LOOPBACK
        and type(port) is int
        and 1 <= port <= 65535
        and parsed.username is None
        and parsed.password is None
        and parsed.path in {"", "/"}
        and not parsed.query
        and not parsed.fragment
    )


def validate_generator_url(url):
    generator_literal("GENERATOR_URL", url)
    try:
        if bundled_generator(url):
            return url.rstrip("/")
        if urlsplit(url).scheme != "https":
            raise ValueError(HTTPS_REQUIRED)
        return validated_https_url(url)
    except ValueError as exc:
        raise ValueError(f"{HTTPS_REQUIRED} Invalid server URL or denied destination.") from exc


def generator_pins(value, url):
    generator_literal("GENERATOR_EGRESS_PINS", value)
    pins = issuer_pins(value, url)
    host = urlsplit(url).hostname
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and (pins and address not in pins or not address.is_global and not pins):
        raise ValueError("Private answer servers require an explicit reviewed generator egress pin matching the URL.")
    return pins


def generator_server(backend: str) -> str:
    server = os.getenv("CASE_INTELLIGENCE_GENERATOR_SERVER", "").strip().casefold()
    if backend == "ollama":
        if server and server != "ollama":
            raise ValueError("ollama backend only supports the ollama server")
        return "ollama"
    if backend == "anthropic":
        if server and server not in ANTHROPIC_SERVERS:
            raise ValueError("anthropic backend only supports the anthropic server")
        return "anthropic"
    if backend == "gemini":
        if server and server not in GEMINI_SERVERS:
            raise ValueError("gemini backend only supports the gemini server")
        return "gemini"
    if server and server not in OPENAI_SERVERS:
        raise ValueError("unsupported local generator server")
    return server or "vllm"


def validate_generator_environment(environment):
    endpoint = environment.get("CASE_INTELLIGENCE_GENERATOR_URL", "").strip()
    if not solo_loopback_generator(endpoint, environment):
        validate_generator_url(endpoint)
    for key, value in environment.items():
        if key.startswith("CASE_INTELLIGENCE_GENERATOR_"):
            generator_literal(key, value)
    if not bundled_generator(endpoint) and not solo_loopback_generator(endpoint, environment):
        generator_pins(environment.get("CASE_INTELLIGENCE_GENERATOR_EGRESS_PINS", ""), endpoint)

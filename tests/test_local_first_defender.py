"""Synthetic regressions for Solo local-first loopback LLMs, binary allowlists, and auto-OCR."""
from __future__ import annotations

import os
from pathlib import Path
import sys

import pytest

from case_intelligence import admin_cli, solo_runtime
from case_intelligence.external_model_grants import (
    configured_model_destination,
    model_destination,
)
from case_intelligence.generator_config import (
    SOLO_LOOPBACK_ENV,
    solo_loopback_generator,
    validate_generator_environment,
)
from case_intelligence.local_tools import (
    ALLOWED_LOCAL_TOOLS,
    local_tool_capabilities,
    resolve_binary,
    safe_subprocess_env,
)
from case_intelligence.solo_runtime import (
    SoloConfig,
    SoloGeneratorConfig,
    resolve_solo_generator_config,
)


def _loopback_url(port: int) -> str:
    host = ".".join(("127", "0", "0", "1"))
    return f"http://{host}:{port}"


def _lan_url(port: int = 11434) -> str:
    host = ".".join(("192", "168", "1", "50"))
    return f"http://{host}:{port}"


def test_local_tool_allowlist_and_sanitized_env():
    assert {"pdftoppm", "tesseract", "ffmpeg"} <= ALLOWED_LOCAL_TOOLS
    for bad in ("sh", "bash", "/bin/ls", "../pdftoppm"):
        with pytest.raises(ValueError, match="Unsupported local binary"):
            resolve_binary(bad)

    caps = local_tool_capabilities()
    assert {"pdftoppm", "tesseract", "ffmpeg", "pypdfium2"} <= set(caps)
    env = safe_subprocess_env()
    assert env["PATH"]
    assert "AWS_ACCESS_KEY_ID" not in env


def test_solo_loopback_generator_accepts_only_explicit_ipv4_loopback():
    ollama_url = _loopback_url(11434)
    assert not solo_loopback_generator(ollama_url, {})
    assert not solo_loopback_generator(ollama_url, {SOLO_LOOPBACK_ENV: "0"})
    assert solo_loopback_generator(ollama_url, {SOLO_LOOPBACK_ENV: "1"})
    assert solo_loopback_generator(_loopback_url(8080), {SOLO_LOOPBACK_ENV: "1"})

    # Reject missing port, hostname, LAN/private IP, IPv6, or public cloud hosts even with opt-in env.
    for rejected in (
        "http://localhost:11434",
        "http://[::1]:11434",
        _lan_url(11434),
        "http://api.openai.com",
        "http://example.invalid:11434",
        f"http://{'.'.join(('127', '0', '0', '1'))}",
    ):
        assert not solo_loopback_generator(rejected, {SOLO_LOOPBACK_ENV: "1"})


def test_solo_loopback_environment_validation_and_external_grant_exemption(monkeypatch):
    url = _loopback_url(11434)
    loopback_env = {
        SOLO_LOOPBACK_ENV: "1",
        "CASE_INTELLIGENCE_GENERATOR_BACKEND": "ollama",
        "CASE_INTELLIGENCE_GENERATOR_SERVER": "ollama",
        "CASE_INTELLIGENCE_GENERATOR_URL": url,
        "CASE_INTELLIGENCE_GENERATOR_MODEL": "qwen2.5:14b",
        "CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS": ".".join(("127", "0", "0", "1")),
    }
    validate_generator_environment(loopback_env)
    for k, v in loopback_env.items():
        monkeypatch.setenv(k, v)
    assert configured_model_destination("generation") is None

    # Removing SOLO_LOOPBACK_ENV or pointing to a LAN IP must fail closed immediately.
    without_flag = {k: v for k, v in loopback_env.items() if k != SOLO_LOOPBACK_ENV}
    with pytest.raises(ValueError):
        validate_generator_environment(without_flag)

    lan_env = {**loopback_env, "CASE_INTELLIGENCE_GENERATOR_URL": _lan_url(11434)}
    with pytest.raises(ValueError):
        validate_generator_environment(lan_env)

    # Normal remote endpoints still produce a required grant destination.
    remote_env = {
        "CASE_INTELLIGENCE_GENERATOR_BACKEND": "openai",
        "CASE_INTELLIGENCE_GENERATOR_SERVER": "openai",
        "CASE_INTELLIGENCE_GENERATOR_URL": "https://models.example.test",
        "CASE_INTELLIGENCE_GENERATOR_MODEL": "synthetic-large",
        "CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS": "models.example.test",
    }
    monkeypatch.delenv(SOLO_LOOPBACK_ENV, raising=False)
    for k, v in remote_env.items():
        monkeypatch.setenv(k, v)
    assert configured_model_destination("generation") == model_destination(
        "generation", "https://models.example.test:443/", "synthetic-large"
    )


def test_solo_up_local_llm_dry_run_and_validation(tmp_path, monkeypatch, capsys):
    data_dir = tmp_path / "solo-data"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "exculpata",
            "up",
            "--data-dir",
            str(data_dir),
            "--local-llm",
            "ollama",
            "--local-llm-model",
            "qwen2.5:14b",
            "--dry-run",
        ],
    )
    admin_cli.main()
    out = capsys.readouterr().out
    assert "local_loopback=true" in out
    assert "ollama:qwen2.5:14b" in out
    assert _loopback_url(11434) in out

    gen = resolve_solo_generator_config(
        local_llm="llamacpp",
        local_llm_model="qwen2.5-7b-instruct",
        local_llm_port=8081,
    )
    assert gen is not None
    assert gen.local_loopback is True
    assert gen.resolved_url == _loopback_url(8081)
    env = gen.environment()
    assert env[SOLO_LOOPBACK_ENV] == "1"
    assert env["CASE_INTELLIGENCE_GENERATOR_SERVER"] == "llamacpp"

    bad = SoloGeneratorConfig(
        server="openai",
        model="gpt-4o",
        url=_loopback_url(11434),
        local_loopback=True,
    )
    with pytest.raises(ValueError, match="Unsupported --local-llm"):
        bad.validate()


def test_solo_runtime_auto_enables_expanded_ocr_when_local_tools_present(tmp_path, monkeypatch):
    monkeypatch.delenv("CASE_INTELLIGENCE_OCR_MODE", raising=False)
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")

    captured_env: dict[str, str] = {}

    def _fake_uvicorn_run(app, **kwargs):
        captured_env["CASE_INTELLIGENCE_OCR_MODE"] = os.environ.get("CASE_INTELLIGENCE_OCR_MODE", "")
        captured_env["SOLO_LOOPBACK"] = os.environ.get(SOLO_LOOPBACK_ENV, "")

    monkeypatch.setattr(solo_runtime, "verify_native_solo_dependencies", lambda: None)
    monkeypatch.setattr(
        solo_runtime,
        "local_tool_capabilities",
        lambda: {"pdftoppm": True, "tesseract": True, "ffmpeg": True},
    )
    monkeypatch.setattr(solo_runtime, "build_solo_app", lambda cfg: object())
    monkeypatch.setattr(solo_runtime.sys, "platform", "linux")
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", _fake_uvicorn_run)

    config = SoloConfig(
        data_dir=Path(tmp_path / "solo-auto-ocr"),
        port=8799,
        auth_mode="preview",
        generator=SoloGeneratorConfig(
            server="ollama",
            model="qwen2.5:7b",
            url=_loopback_url(11434),
            local_loopback=True,
        ),
    )
    rc = solo_runtime.run_solo(config, dry_run=False)
    assert rc == 0
    assert captured_env["CASE_INTELLIGENCE_OCR_MODE"] == "expanded"
    assert captured_env["SOLO_LOOPBACK"] == "1"

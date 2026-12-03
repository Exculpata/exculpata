"""Synthetic regressions for live Solo walkthrough findings (#642)."""
from __future__ import annotations

from email.message import Message
import hashlib
import io
import json
import logging
from pathlib import Path
import urllib.error
import urllib.request

import pytest

from case_intelligence.generation import (
    EvidenceItem,
    GroundedGenerationService,
    OpenAICompatibleGenerator,
    _bounded_json_request,
)
from case_intelligence.generation_errors import (
    GenerationUnavailable,
    GeneratorFailureDiagnostic,
    sanitize_request_id,
)
from case_intelligence.source_admission import LoadFileAdmissionError, validate_load_file

ROOT = Path(__file__).resolve().parents[1]


class _FailingHTTPOpener:
    def __init__(self, status: int, *, headers: dict[str, str] | None = None, body: bytes = b"") -> None:
        self.status = status
        self.headers = headers or {}
        self.body = body
        self.body_read = False

    def open(self, request, timeout=None):
        msg = Message()
        for key, value in self.headers.items():
            msg[key] = value
        opener = self

        class _BodyStream(io.BytesIO):
            def read(self, *args, **kwargs):
                opener.body_read = True
                return super().read(*args, **kwargs)

        raise urllib.error.HTTPError(
            request.full_url, self.status, "Upstream error", msg, _BodyStream(self.body)
        )


class _StaticJSONOpener:
    def __init__(self, payload: dict[str, object]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def open(self, request, timeout=None):
        raw = self._raw

        class _Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, limit=-1):
                return raw[:limit] if limit >= 0 else raw

        return _Response()


@pytest.mark.parametrize(
    ("status", "expected_category"),
    [
        (401, "auth"),
        (403, "auth"),
        (404, "model_unavailable"),
        (400, "payload_rejected"),
        (422, "payload_rejected"),
        (429, "rate_limited"),
        (502, "gateway_transport"),
        (503, "gateway_transport"),
    ],
)
def test_bounded_json_request_classifies_http_errors_without_leaking_secrets_or_bodies(
    caplog, status: int, expected_category: str
):
    secret_key = "sk-synthetic-never-log-this-key"
    secret_prompt = "CONFIDENTIAL_SYNTHETIC_PROMPT_TEXT"
    provider_body = b'{"error":{"message":"SYNTHETIC_PROVIDER_BODY_DO_NOT_LOG"}}'
    opener = _FailingHTTPOpener(
        status,
        headers={"x-request-id": "req_synthetic_01"},
        body=provider_body,
    )

    with caplog.at_level(logging.WARNING, logger="case_intelligence.generation"):
        with pytest.raises(GenerationUnavailable) as exc_info:
            _bounded_json_request(
                "http://generator:8000/v1/chat/completions",
                {"model": "synthetic-model", "messages": [{"role": "user", "content": secret_prompt}]},
                timeout=5.0,
                headers={"Authorization": f"Bearer {secret_key}"},
                opener=opener,
            )

    diag = exc_info.value.diagnostic
    assert isinstance(diag, GeneratorFailureDiagnostic)
    assert diag.category == expected_category
    assert diag.status_code == status
    assert diag.request_id == "req_synthetic_01"
    assert opener.body_read is False

    rendered = f"{exc_info.value} {diag.summary()} {caplog.text}"
    assert secret_key not in rendered
    assert secret_prompt not in rendered
    assert "SYNTHETIC_PROVIDER_BODY_DO_NOT_LOG" not in rendered
    assert f"HTTP {status}" in diag.summary()
    assert "req_synthetic_01" in diag.summary()


def test_sanitize_request_id_rejects_unsafe_header_values():
    assert sanitize_request_id({"x-request-id": "req_abc-123.4"}) == "req_abc-123.4"
    assert sanitize_request_id({"x-request-id": "bad value with spaces"}) == ""
    assert sanitize_request_id({"x-request-id": "bad\nheader"}) == ""


def test_generator_availability_records_sanitized_diagnostic_for_missing_model(monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_GENERATOR_ALLOWED_HOSTS", "generator")
    opener = _StaticJSONOpener({"data": [{"id": "other-synthetic-model"}]})
    client = OpenAICompatibleGenerator(
        "http://generator:8000",
        "missing-synthetic-model",
        opener=opener,
        schema_mode="skip",
        schema_server="openai",
    )
    generator = GroundedGenerationService(client)
    evidence = (
        EvidenceItem(
            evidence_id="S1",
            source_name="ledger.txt",
            location="Page 1",
            excerpt="Synthetic excerpt text.",
        ),
    )

    with pytest.raises(GenerationUnavailable) as exc_info:
        generator.answer("What does the synthetic ledger say?", evidence)

    diag = exc_info.value.diagnostic
    assert diag is not None
    assert diag.category == "model_unavailable"
    assert diag.status_code == 200
    assert "configured model is unavailable" in diag.summary()


def test_darwin_load_file_admission_validates_dat_opt_lfp_without_procfs(tmp_path, monkeypatch):
    monkeypatch.setattr("case_intelligence.source_admission.load_files.sys.platform", "darwin")

    dat = tmp_path / "production.dat"
    dat_bytes = "þBEGBATESþ\x14þTITLEþ\nþDEF-000001þ\x14þSynthetic memoþ\n".encode("utf-8")
    dat.write_bytes(dat_bytes)

    opt = tmp_path / "images.opt"
    opt.write_text("DEF-000001,VOL001,IMAGES\\001\\DEF-000001.tif,Y,,,1\n", encoding="utf-8")

    lfp = tmp_path / "images.lfp"
    lfp.write_text("IM,DEF-000001,D,0,@VOL001;IMAGES\\001;DEF-000001.tif;2,0\n", encoding="utf-8")

    def read_digest(bound, validated_suffix):
        assert validated_suffix == ".dat"
        with bound.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    digest = validate_load_file(dat, suffix=".dat", read_validated=read_digest)
    assert digest == hashlib.sha256(dat_bytes).hexdigest()
    assert validate_load_file(opt, suffix=".opt") is None
    assert validate_load_file(lfp, suffix=".lfp") is None

    # Fail-closed checks still hold on Darwin: symlinks and binary signatures are rejected.
    link = tmp_path / "link.dat"
    link.symlink_to(dat)
    with pytest.raises(LoadFileAdmissionError) as sym_err:
        validate_load_file(link, suffix=".dat")
    assert sym_err.value.code == "unsafe_file"

    binary = tmp_path / "fake.dat"
    binary.write_bytes(b"PK\x03\x04not a dat file\n")
    with pytest.raises(LoadFileAdmissionError) as bin_err:
        validate_load_file(binary, suffix=".dat")
    assert bin_err.value.code == "binary_signature"


def test_walkthrough_and_setup_docs_point_to_matter_setup_model_grants():
    for rel_path in (
        "docs/WALKTHROUGH_DEMO.md",
        "docs/INSTALL.md",
        "docs/MODEL_CONFIGURATION.md",
        "README.md",
    ):
        text = (ROOT / rel_path).read_text(encoding="utf-8")
        assert "Matter Settings" not in text, f"{rel_path} still references Matter Settings"
        assert "setup#model-grants" in text, f"{rel_path} should reference /setup#model-grants"

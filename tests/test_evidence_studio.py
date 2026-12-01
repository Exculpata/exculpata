"""Synthetic regressions for the zero-build-step Split-Pane Evidence Studio (Track 3)."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from case_intelligence.workbench import create_workbench_app
from tests.test_saved_answer_report_support import cedar, save_answer  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = ROOT / "src" / "case_intelligence" / "static"


def test_evidence_studio_support_partial_serves_pdf_and_transcript_and_denies_cross_matter(
    cedar, monkeypatch
):
    client, _bench, matter, _documents = cedar
    _conversation, _message, citations = save_answer(cedar, monkeypatch, ("pdf", "transcript"))
    assert len(citations) >= 2
    pdf_citation = next(c for c in citations if c.evidence_kind != "transcript")
    audio_citation = next(c for c in citations if c.evidence_kind == "transcript")

    # Authorized PDF partial returns reusable support-pane HTML with no-store caching.
    pdf_partial = client.get(f"/matters/{matter.slug}/support/{pdf_citation.support_token}")
    assert pdf_partial.status_code == 200
    assert pdf_partial.headers.get("cache-control") == "no-store"
    assert 'id="support-pane"' in pdf_partial.text
    assert "data-evidence-close" in pdf_partial.text
    assert "Inspection note.pdf" in pdf_partial.text
    assert "<!doctype html>" not in pdf_partial.text.lower()
    assert f"/matters/{matter.slug}/support/" not in pdf_partial.text
    assert f"return_to=/matters/{matter.slug}%3Fsupport%3D{pdf_citation.support_token}" in pdf_partial.text

    # Authorized transcript partial includes media playback seeking attributes.
    audio_partial = client.get(
        f"/matters/{matter.slug}/support/{audio_citation.support_token}",
        params={"play": "1"},
    )
    assert audio_partial.status_code == 200
    assert audio_partial.headers.get("cache-control") == "no-store"
    assert "data-support-media" in audio_partial.text
    assert 'data-autoplay="true"' in audio_partial.text
    assert "data-support-play" in audio_partial.text

    # Unknown support token fails closed with 404.
    missing = client.get(f"/matters/{matter.slug}/support/{'0' * 40}")
    assert missing.status_code == 404

    # Base page renders command palette dialog, studio drawer, and versioned assets.
    home = client.get(f"/matters/{matter.slug}/home")
    assert home.status_code == 200
    assert "evidence-studio.css?v=" in home.text
    assert "evidence-studio.js?v=" in home.text
    assert "data-evidence-studio-drawer" in home.text
    assert "data-command-palette" in home.text

    # Cross-matter isolation: Matter A's support token cannot be opened under Matter B.
    other = client.post(
        "/matters",
        data={"name": "Synthetic Separate Matter"},
        follow_redirects=False,
    )
    assert other.status_code == 303
    other_slug = other.headers["location"].split("/matters/")[1].split("/")[0]
    denied = client.get(
        f"/matters/{other_slug}/support/{pdf_citation.support_token}",
        follow_redirects=False,
    )
    assert denied.status_code == 404


def test_evidence_studio_partial_requires_authentication(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    app = create_workbench_app(
        tmp_path / "runtime",
        auth_mode="preview",
        secure_cookie=False,
        learned_retrieval=False,
        background_ingestion=False,
        malware_scan_mode="disabled",
    )
    with TestClient(app) as client:
        anon = client.get("/matters/missing/support/" + "a" * 40, follow_redirects=False)
        assert anon.status_code == 303


def test_evidence_studio_assets_are_zero_hex_and_valid_javascript():
    css = (STATIC_DIR / "evidence-studio.css").read_text(encoding="utf-8")
    assert re.search(r"#[0-9a-fA-F]{3,8}\b", css) is None, "evidence-studio.css must use --x-* tokens, not hex colors"
    assert "rgba(" not in css and "rgb(" not in css
    assert "z-index: 125;" in css

    js_path = STATIC_DIR / "evidence-studio.js"
    js_text = js_path.read_text(encoding="utf-8")
    assert ".find-document" in js_text and ".source-table-row" in js_text and "[data-review-row]" in js_text
    assert "stopDrawerMedia" in js_text
    assert r"/^\/matters\/([^/]+)\/?$/" in js_text
    result = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"node --check failed: {result.stderr}"

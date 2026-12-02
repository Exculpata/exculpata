"""Synthetic regressions for Track 4: Air-Gapped Offline Courtroom Binder Export."""
from __future__ import annotations

import hashlib
import io
import json
import zipfile

from fastapi.testclient import TestClient

from case_intelligence.courtroom_binder import (
    COURTROOM_BINDER_SCHEMA,
    _safe_exhibit_filename,
    build_courtroom_binder_artifact,
)
from case_intelligence.work_product_exports import ExportArtifact, ExportProblem
import pytest
from case_intelligence.workbench import create_workbench_app
from tests.test_saved_answer_report_support import cedar, save_answer  # noqa: F401


def test_courtroom_binder_packages_verified_originals_offline_html_and_preserves_standard_export(
    cedar, monkeypatch
):
    client, _bench, matter, _documents = cedar
    save_answer(cedar, monkeypatch, ("pdf", "transcript"))

    # 1. Download opt-in Courtroom Binder ZIP.
    response = client.get(f"/matters/{matter.slug}/courtroom-binder")
    assert response.status_code == 200, response.text
    assert response.headers.get("content-type") == "application/zip"
    assert response.headers.get("cache-control") == "no-store"

    with zipfile.ZipFile(io.BytesIO(response.content), "r") as zf:
        names = set(zf.namelist())
        assert "index.html" in names
        assert "manifest.json" in names

        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["schema"] == COURTROOM_BINDER_SCHEMA
        assert manifest["matter_slug"] == matter.slug
        assert manifest["original_source_files_included"] is True
        assert manifest["total_files"] == len(manifest["files"])

        # Verify every single member's actual SHA-256 and byte length matches manifest.json.
        manifest_by_path = {entry["path"]: entry for entry in manifest["files"]}
        assert set(manifest_by_path) == names - {"manifest.json"}
        for path, entry in manifest_by_path.items():
            raw = zf.read(path)
            assert len(raw) == entry["bytes"]
            assert hashlib.sha256(raw).hexdigest() == entry["sha256"]

        # Originals include both the synthetic PDF and WAV recording.
        original_paths = [p for p in names if p.startswith("originals/")]
        assert any(p.endswith(".pdf") for p in original_paths)
        assert any(p.endswith(".wav") for p in original_paths)
        assert any(p.startswith("work-product/") for p in names)

        # Offline index.html must be 100% air-gap safe (zero http:// or https:// URLs).
        index_html = zf.read("index.html").decode("utf-8")
        assert "http://" not in index_html
        assert "https://" not in index_html
        assert "Inspection note.pdf" in index_html
        assert "<audio " in index_html

    # 2. Standard /export remains completely unchanged (original_source_files_included: False).
    standard = client.get(f"/matters/{matter.slug}/export")
    assert standard.status_code == 200
    with zipfile.ZipFile(io.BytesIO(standard.content), "r") as std_zip:
        std_manifest = json.loads(std_zip.read("manifest.json").decode("utf-8"))
        assert std_manifest["original_source_files_included"] is False


def test_courtroom_binder_requires_authentication(tmp_path, monkeypatch):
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
        anon = client.get("/matters/missing/courtroom-binder", follow_redirects=False)
        assert anon.status_code == 303


def test_safe_exhibit_filename_preserves_extension_when_truncating():
    long_name = ("a" * 140) + ".pdf"
    result = _safe_exhibit_filename("doc123", long_name)
    assert result.endswith(".pdf")
    assert len(result.split("_", 1)[1]) <= 96


def test_courtroom_binder_fails_closed_when_original_fails_digest_verification(cedar, monkeypatch):
    client, bench, matter, documents = cedar
    save_answer(cedar, monkeypatch, ("pdf", "transcript"))
    pdf_doc = documents["pdf"]
    source_path = bench.source_store(matter).source_path(pdf_doc.document_id, verify_digest=False)
    source_path.write_bytes(b"corrupted original bytes")

    response = client.get(f"/matters/{matter.slug}/courtroom-binder")
    assert response.status_code == 409
    assert "verification failed" in response.text.lower()


def test_courtroom_binder_enforces_size_budget_before_reading_original(cedar, monkeypatch):
    _client, bench, matter, documents = cedar
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("note.txt", b"small")
    base_artifact = ExportArtifact(filename="base.zip", media_type="application/zip", body=buf.getvalue())
    store = bench.source_store(matter)
    with pytest.raises(ExportProblem, match="offline export limit"):
        build_courtroom_binder_artifact(
            matter=matter,
            base_artifact=base_artifact,
            source_store=store,
            documents=list(documents.values()),
            max_bytes=64,
        )


def test_courtroom_binder_is_linked_from_case_file_and_export_readiness(cedar, monkeypatch):
    client, _bench, matter, _documents = cedar
    save_answer(cedar, monkeypatch, ("pdf", "transcript"))

    binder_href = f'href="/matters/{matter.slug}/courtroom-binder"'

    case_file = client.get(f"/matters/{matter.slug}/work-product")
    assert case_file.status_code == 200
    assert binder_href in case_file.text
    assert "Export Offline Courtroom Binder" in case_file.text

    readiness = client.get(f"/matters/{matter.slug}/export-readiness")
    assert readiness.status_code == 200
    assert binder_href in readiness.text
    assert "Export Offline Courtroom Binder" in readiness.text
    assert "Original source files are not included in the bundle." in readiness.text
    assert "verified retained originals" in readiness.text

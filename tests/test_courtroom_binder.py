"""Synthetic regressions for Track 4: Air-Gapped Offline Courtroom Binder Export."""
from __future__ import annotations

import hashlib
import io
import json
import zipfile

from fastapi.testclient import TestClient

from case_intelligence.courtroom_binder import COURTROOM_BINDER_SCHEMA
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

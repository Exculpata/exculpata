"""Synthetic regressions for 100X Defense Harness Phase 3."""
from __future__ import annotations

import base64
import io
import zipfile
from types import SimpleNamespace
import pytest
from fastapi.testclient import TestClient

from case_intelligence.case_assistant_tools import AssistantAccessError, MatterToolRuntime
from case_intelligence.courtroom_binder import INDEX_MEMBER, build_courtroom_binder_artifact
from case_intelligence.discovery_triage import build_discovery_triage_briefing
from case_intelligence.solo_runtime import (
    SoloConfig,
    build_solo_app,
    seed_solo_demo_matter,
    sync_solo_production_index,
)
from case_intelligence.work_product_exports import ExportArtifact
from case_intelligence.workbench_assistant import WorkbenchToolBackend

# Minimal valid 1x1 transparent PNG (67 bytes).
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def test_inspect_page_image_digest_verification_and_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "vision-p3", port=8789, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        store = bench.source_store(matter)
        img_doc, _ = store.store_stream(
            "exhibit_photo.png",
            "image/png",
            io.BytesIO(_TINY_PNG),
            retain_extraction_failure=True,
        )

        # Unscoped visual inspection verifies digest and returns bounded base64 + SourceRef.
        backend = WorkbenchToolBackend(bench, actor_id)
        rt = MatterToolRuntime(matter.matter_id, actor_id, backend)
        out = rt.invoke("inspect_page_image", {"document_id": img_doc.document_id, "focus": "Check margin notes"}, call_id="v1")
        assert out["available"] is True
        assert out["media_type"] == "image/png"
        assert out["bytes"] == len(_TINY_PNG)
        assert base64.b64decode(out["image_base64"]) == _TINY_PNG
        assert "machine-derived" in out["machine_derived_notice"].lower()
        assert len(out["source_refs"]) == 1
        assert out["source_refs"][0]["document_id"] == img_doc.document_id

        # Document-scoped runtime refuses out-of-scope document_id with AssistantAccessError.
        scoped_rt = MatterToolRuntime(
            matter.matter_id, actor_id, WorkbenchToolBackend(bench, actor_id),
            allowed_document_ids=frozenset(),
        )
        with pytest.raises(AssistantAccessError):
            scoped_rt.invoke("inspect_page_image", {"document_id": img_doc.document_id}, call_id="v2")


def test_discovery_triage_briefing_emits_cited_attorney_gated_proposals(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "triage-p3", port=8790, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        sync_solo_production_index(app)
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        backend = WorkbenchToolBackend(bench, actor_id)

        before_notes = bench.workspace.all_notebook_items(matter.matter_id, actor_id)
        briefing = build_discovery_triage_briefing(backend, matter.matter_id, limit=25)
        after_notes = bench.workspace.all_notebook_items(matter.matter_id, actor_id)

        # Strictly attorney-gated: zero mutations to saved case memory.
        assert len(before_notes) == len(after_notes)
        assert briefing.missing_reference_count >= 2
        assert briefing.unavailable_count >= 1
        categories = {p.category for p in briefing.proposals}
        assert "discovery_demand" in categories
        assert "investigation_plan" in categories
        assert all(p.citations for p in briefing.proposals)


def test_courtroom_binder_renders_interactive_trial_prep_dossier_tabs(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "binder-p3", port=8791, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app):
        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        store = bench.source_store(matter)

        base_buf = io.BytesIO()
        with zipfile.ZipFile(base_buf, "w") as zf:
            zf.writestr("report.md", "# Synthetic report\n")
        base_artifact = ExportArtifact(
            filename="work-product.zip",
            media_type="application/zip",
            body=base_buf.getvalue(),
        )
        ready_docs = [d for d in store.documents.values() if d.state == "ready"][:2]
        artifact = build_courtroom_binder_artifact(
            matter=SimpleNamespace(display_name=matter.display_name, slug=matter.slug),
            base_artifact=base_artifact,
            source_store=store,
            documents=ready_docs,
            trial_prep_dossiers=[
                {
                    "category": "witness_dossier",
                    "title": "Cross-Examination Dossier: Maren Holt",
                    "detail": "March 14 wire date impeachment sequence.",
                    "status": "confirmed",
                },
                {
                    "category": "element_map",
                    "title": "Count 1 Element Map: 10% Equity Threshold",
                    "detail": "Dilution from 1,000,000 to 1,250,000 shares yields 8%.",
                    "status": "confirmed",
                },
                {
                    "category": "discovery_demand",
                    "title": "Supplemental Demand: DEF000011-DEF000012",
                    "detail": "Missing Bates range referenced in forensic memo.",
                    "status": "needs_review",
                },
            ],
        )
        with zipfile.ZipFile(io.BytesIO(artifact.body), "r") as zf:
            html_text = zf.read(INDEX_MEMBER).decode("utf-8")
        assert 'id="trial-prep-dossiers"' in html_text
        assert 'data-tab="witness_dossier"' in html_text
        assert 'data-tab="element_map"' in html_text
        assert 'data-tab="discovery_demand"' in html_text
        assert "Cross-Examination Dossier: Maren Holt" in html_text
        assert "Count 1 Element Map: 10% Equity Threshold" in html_text
        assert "Supplemental Demand: DEF000011-DEF000012" in html_text

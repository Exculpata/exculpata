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


def test_multimodal_image_payload_delivery_across_openai_anthropic_and_gemini():
    import json
    from case_intelligence.case_assistant import (
        AnthropicAssistantClient,
        CaseAssistant,
        GeminiAssistantClient,
        OpenAIAssistantClient,
    )

    class _FakeResp:
        def __init__(self, payload: dict[str, object]) -> None:
            self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

    b64_png = base64.b64encode(_TINY_PNG).decode("ascii")

    class _VisionBackend:
        def authorize(self, matter_id, actor_id):
            return True

        def inspect_page_image(self, matter_id, *, document_id, page=1, focus="", document_ids=None):
            return {
                "available": True,
                "document_id": document_id,
                "source_name": "scan.png",
                "location": "Image",
                "media_type": "image/png",
                "bytes": len(_TINY_PNG),
                "image_sha256": "deadbeef",
                "focus": focus,
                "machine_derived_notice": "Machine-derived.",
                "image_base64": b64_png,
                "source_refs": [{"document_id": document_id, "source_name": "scan.png", "location": "Image"}],
            }

    final_json = json.dumps({
        "answerable": False, "summary": "Checked.", "findings": [], "gaps": [], "competing_accounts": [], "proposals": [],
    })

    # 1. OpenAI receives image_url data URI and strips image_base64 from tool JSON text.
    oa_bodies: list[dict[str, object]] = []

    class _OAOpener:
        def open(self, req, *, timeout):
            oa_bodies.append(json.loads(req.data.decode("utf-8")))
            if len(oa_bodies) == 1:
                return _FakeResp({"choices": [{"message": {"content": "", "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "inspect_page_image", "arguments": '{"document_id":"d1"}'}}
                ]}}]})
            return _FakeResp({"choices": [{"message": {"content": final_json}}]})

    CaseAssistant(OpenAIAssistantClient("http://127.0.0.1:8790", "gpt-4o", opener=_OAOpener())).investigate(
        "Inspect scan", MatterToolRuntime("m1", "a1", _VisionBackend()),
    )
    oa_tool_msg = next(m for m in oa_bodies[1]["messages"] if m.get("role") == "tool")
    assert "image_base64" not in oa_tool_msg["content"]
    oa_img_msg = oa_bodies[1]["messages"][-1]
    assert oa_img_msg["role"] == "user"
    assert oa_img_msg["content"][1]["type"] == "image_url"
    assert oa_img_msg["content"][1]["image_url"]["url"] == f"data:image/png;base64,{b64_png}"

    # 2. Anthropic receives native image block inside tool_result content.
    anth_bodies: list[dict[str, object]] = []

    class _AnthOpener:
        def open(self, req, *, timeout):
            anth_bodies.append(json.loads(req.data.decode("utf-8")))
            if len(anth_bodies) == 1:
                return _FakeResp({"content": [{"type": "tool_use", "id": "tu1", "name": "inspect_page_image", "input": {"document_id": "d1"}}]})
            return _FakeResp({"content": [{"type": "text", "text": final_json}]})

    CaseAssistant(AnthropicAssistantClient("http://127.0.0.1:8790", "claude-sonnet-4-20250514", opener=_AnthOpener())).investigate(
        "Inspect scan", MatterToolRuntime("m1", "a1", _VisionBackend()),
    )
    anth_tr = anth_bodies[1]["messages"][-1]["content"][0]
    assert anth_tr["type"] == "tool_result"
    assert anth_tr["content"][1]["type"] == "image"
    assert anth_tr["content"][1]["source"]["data"] == b64_png

    # 3. Gemini receives inlineData part alongside functionResponse.
    gem_bodies: list[dict[str, object]] = []

    class _GemOpener:
        def open(self, req, *, timeout):
            gem_bodies.append(json.loads(req.data.decode("utf-8")))
            if len(gem_bodies) == 1:
                return _FakeResp({"candidates": [{"content": {"parts": [{"functionCall": {"name": "inspect_page_image", "args": {"document_id": "d1"}}}]}}]})
            return _FakeResp({"candidates": [{"content": {"parts": [{"text": final_json}]}}]})

    CaseAssistant(GeminiAssistantClient("http://127.0.0.1:8790", "gemini-2.5-pro", opener=_GemOpener())).investigate(
        "Inspect scan", MatterToolRuntime("m1", "a1", _VisionBackend()),
    )
    gem_parts = gem_bodies[1]["contents"][-1]["parts"]
    assert gem_parts[1]["inlineData"]["mimeType"] == "image/png"
    assert gem_parts[1]["inlineData"]["data"] == b64_png


def test_courtroom_binder_route_populates_saved_trial_prep_dossiers(tmp_path, monkeypatch):
    from case_intelligence.workbench import LOGIN_CHALLENGE_COOKIE

    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    config = SoloConfig(data_dir=tmp_path / "binder-route-p3", port=8792, auth_mode="preview", demo="meridian-ledger")
    seed_solo_demo_matter(config)

    app = build_solo_app(config)
    with TestClient(app) as client:
        assert client.get("/auth/login").status_code == 200
        login_resp = client.post(
            "/auth/login",
            data={
                "identity_subject": "taylor-morgan",
                "login_challenge": client.cookies.get(LOGIN_CHALLENGE_COOKIE),
                "next": "/",
            },
            follow_redirects=False,
        )
        assert login_resp.status_code == 303

        bench = app.state.workbench
        actor_id = "development-taylor-morgan"
        matter = bench.workspace.list_matters(actor_id)[0]
        bench.workspace.create_notebook_item(
            matter.matter_id,
            actor_id,
            item_type="note",
            status="confirmed",
            title="Witness Dossier: Maren Holt",
            body="Chronological impeachment table for attorney review.",
            origin="manual",
        )
        resp = client.get(f"/matters/{matter.slug}/courtroom-binder")
        assert resp.status_code == 200
        assert resp.headers.get("content-type") == "application/zip"
        with zipfile.ZipFile(io.BytesIO(resp.content), "r") as zf:
            html_text = zf.read(INDEX_MEMBER).decode("utf-8")
        assert 'id="trial-prep-dossiers"' in html_text
        assert "Witness Dossier: Maren Holt" in html_text

"""Synthetic regressions for Visual Evidence Studio 2.0, owner PDFs, SSE, and Binder 2.0."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import re
import zipfile

from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
import pytest

from case_intelligence.courtroom_binder import COURTROOM_BINDER_SCHEMA, INDEX_MEMBER
from case_intelligence.review_bench_v2 import extract_pdf_pages
from tests.test_saved_answer_report_support import ACTOR, cedar, inspection_pdf, save_answer  # noqa: F401


def _extract_csrf(html_text: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_text)
    assert match is not None, "CSRF token input not found in response HTML"
    return match.group(1)


def _extract_hidden_input(html_text: str, name: str) -> str:
    match = re.search(rf'name="{re.escape(name)}"\s+value="([^"]*)"', html_text)
    assert match is not None, f"Hidden input {name!r} not found in response HTML"
    return match.group(1)


def _two_frame_tiff_bytes() -> bytes:
    buf = io.BytesIO()
    img1 = Image.new("RGB", (320, 240), color=(240, 245, 250))
    img2 = Image.new("RGB", (320, 240), color=(220, 230, 240))
    img1.save(buf, format="TIFF", save_all=True, append_images=[img2])
    return buf.getvalue()


def _text_pdf_bytes(text: str, *, owner_password: str = "", user_password: str = "") -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)}),
    })
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 36 740 Td ({text}) Tj ET".encode("latin1"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    if owner_password or user_password:
        writer.encrypt(user_password=user_password, owner_password=owner_password or user_password)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_visual_page_image_pdf_tiff_and_support_drawer(cedar):
    client, bench, matter, documents = cedar
    store = bench.source_store(matter)
    pdf_doc = documents["pdf"]
    pdf_token = store.action_token(pdf_doc)

    # 1. PDF original page renders real PNG bytes.
    png_resp = client.get(f"/matters/{matter.slug}/sources/{pdf_token}/page-image?page=1")
    assert png_resp.status_code == 200, png_resp.text
    assert png_resp.headers.get("content-type") == "image/png"
    assert png_resp.headers.get("cache-control") == "no-store"
    assert png_resp.content.startswith(b"\x89PNG\r\n\x1a\n")

    # Out-of-range page fails closed.
    bad_page = client.get(f"/matters/{matter.slug}/sources/{pdf_token}/page-image?page=99")
    assert bad_page.status_code in {400, 404, 422}

    # 2. Multi-page TIFF renders frame 2 PNG bytes cleanly.
    store.malware_scan_mode = "disabled"
    tiff_doc, _ = store.store_stream("scan_bundle.tif", "image/tiff", io.BytesIO(_two_frame_tiff_bytes()))
    bench.index_document(matter, tiff_doc.document_id)
    tiff_token = store.action_token(tiff_doc)
    tiff_p2 = client.get(f"/matters/{matter.slug}/sources/{tiff_token}/page-image?page=2")
    assert tiff_p2.status_code == 200, tiff_p2.text
    assert tiff_p2.content.startswith(b"\x89PNG\r\n\x1a\n")

    # 3. Support drawer renders visual toggle + page image URL without /support/ self-links.
    unit = pdf_doc.parsed_units()[0]
    wc = bench._citation(matter, bench._candidate(matter, pdf_doc, unit, 1), store=store)
    support_resp = client.get(f"/matters/{matter.slug}/support/{wc.support_token}")
    assert support_resp.status_code == 200, support_resp.text
    assert "data-visual-pane" in support_resp.text
    assert f"/matters/{matter.slug}/sources/{pdf_token}/page-image" in support_resp.text
    assert f"/support/{wc.support_token}" not in support_resp.text

    sup_img = client.get(f"/matters/{matter.slug}/support/{wc.support_token}/page-image")
    assert sup_img.status_code == 200
    assert sup_img.content.startswith(b"\x89PNG\r\n\x1a\n")

    # 4. Source Review page includes visual viewer, Compare button, and Re-OCR button.
    rev_resp = client.get(f"/matters/{matter.slug}/sources/{pdf_token}")
    assert rev_resp.status_code == 200
    assert "data-visual-pane" in rev_resp.text
    assert f"/matters/{matter.slug}/compare" in rev_resp.text
    assert f"/matters/{matter.slug}/sources/{pdf_token}/re-ocr" in rev_resp.text


def test_compare_side_by_side_and_save_note(cedar):
    client, bench, matter, documents = cedar
    store = bench.source_store(matter)
    left_token = store.action_token(documents["pdf"])
    right_token = store.action_token(documents["transcript"])

    cmp_resp = client.get(f"/matters/{matter.slug}/compare?left={left_token}&right={right_token}")
    assert cmp_resp.status_code == 200, cmp_resp.text
    assert "18 psi" in cmp_resp.text
    assert "I saw the operator stop the exercise" in cmp_resp.text
    assert "data-visual-pane" in cmp_resp.text

    csrf = _extract_csrf(cmp_resp.text)
    post_resp = client.post(
        f"/matters/{matter.slug}/compare/note",
        data={
            "csrf_token": csrf,
            "left_token": left_token,
            "left_unit": "1",
            "left_version_id": _extract_hidden_input(cmp_resp.text, "left_version_id"),
            "left_source_basis": _extract_hidden_input(cmp_resp.text, "left_source_basis"),
            "right_token": right_token,
            "right_unit": "1",
            "right_version_id": _extract_hidden_input(cmp_resp.text, "right_version_id"),
            "right_source_basis": _extract_hidden_input(cmp_resp.text, "right_source_basis"),
            "title": "Gauge vs witness timing note",
            "body": "Compared inspection note against recorded operator recollection.",
        },
        follow_redirects=False,
    )
    assert post_resp.status_code == 303, post_resp.text
    notes = bench.workspace.all_notebook_items(matter.matter_id, ACTOR, include_dismissed=False)
    matched = [n for n in notes if n.title == "Gauge vs witness timing note"]
    assert len(matched) == 1
    assert matched[0].reference_count == 2
    refs = bench.workspace.notebook_references(matter.matter_id, ACTOR, matched[0].item_id)
    assert len(refs) == 2


def test_zero_llm_discovery_triage_and_save_idempotency(cedar):
    client, bench, matter, _documents = cedar
    store = bench.source_store(matter)
    report_pdf = _text_pdf_bytes(
        "Responding unit observed subject near gate. CAD log and 911 call audio not attached."
    )
    rpt_doc, _ = store.store_stream("field_report.pdf", "application/pdf", io.BytesIO(report_pdf))
    bench.index_document(matter, rpt_doc.document_id)

    triage_resp = client.get(f"/matters/{matter.slug}/triage")
    assert triage_resp.status_code == 200, triage_resp.text
    assert "Zero model required" in triage_resp.text
    assert "CAD" in triage_resp.text or "911" in triage_resp.text

    pid_match = re.search(r'name="proposal_id"\s+value="([^"]+)"', triage_resp.text)
    assert pid_match is not None
    proposal_id = pid_match.group(1)
    csrf = _extract_csrf(triage_resp.text)
    before_notes = bench.workspace.all_notebook_items(matter.matter_id, ACTOR, include_dismissed=False)

    save_resp = client.post(
        f"/matters/{matter.slug}/triage/save",
        data={"csrf_token": csrf, "proposal_id": proposal_id},
        follow_redirects=False,
    )
    assert save_resp.status_code == 303, save_resp.text
    after_first = bench.workspace.all_notebook_items(matter.matter_id, ACTOR, include_dismissed=False)
    assert len(after_first) == len(before_notes) + 1

    saved_again = client.post(
        f"/matters/{matter.slug}/triage/save",
        data={"csrf_token": csrf, "proposal_id": proposal_id},
        follow_redirects=False,
    )
    assert saved_again.status_code == 303
    after_second = bench.workspace.all_notebook_items(matter.matter_id, ACTOR, include_dismissed=False)
    assert len(after_second) == len(after_first)


def test_owner_password_pdf_unlock_user_password_fail_closed_and_re_ocr(tmp_path, cedar, monkeypatch):
    owner_pdf = _text_pdf_bytes("Owner locked exhibit OPEN_SYNTHETIC_OK", owner_password="owner-only-secret")
    owner_path = tmp_path / "owner_locked.pdf"
    owner_path.write_bytes(owner_pdf)
    pages = extract_pdf_pages(owner_path)
    assert pages and "OPEN_SYNTHETIC_OK" in pages[0].text

    user_pdf = _text_pdf_bytes("Secret should stay locked", owner_password="owner-secret", user_password="user-secret")
    user_path = tmp_path / "user_locked.pdf"
    user_path.write_bytes(user_pdf)
    with pytest.raises(ValueError, match="Encrypted PDFs"):
        extract_pdf_pages(user_path)

    # Re-OCR endpoint updates PDF units and indexes cleanly.
    client, bench, matter, _documents = cedar
    store = bench.source_store(matter)
    raw_pdf = _text_pdf_bytes("Initial blurry scan")
    scan_doc, _ = store.store_stream("reocr_target.pdf", "application/pdf", io.BytesIO(raw_pdf))
    bench.index_document(matter, scan_doc.document_id)
    token = store.action_token(scan_doc)

    from case_intelligence import pilot_uploads

    monkeypatch.setenv("CASE_INTELLIGENCE_OCR_MODE", "expanded")
    monkeypatch.setattr(
        pilot_uploads,
        "_ocr_pdf_page",
        lambda source, page, **kwargs: pilot_uploads.PdfOcrResult("REOCR_EXTRACTED_MARKER", "recognized"),
    )
    triage_page = client.get(f"/matters/{matter.slug}/triage")
    csrf = _extract_csrf(triage_page.text)
    reocr_resp = client.post(
        f"/matters/{matter.slug}/sources/{token}/re-ocr",
        data={"csrf_token": csrf, "return_to": f"/matters/{matter.slug}/sources/{token}"},
        follow_redirects=False,
    )
    assert reocr_resp.status_code == 303, reocr_resp.text
    updated = store.get(scan_doc.document_id)
    assert any("REOCR_EXTRACTED_MARKER" in u.text for u in updated.parsed_units())


def test_transcript_segments_partial_and_sse_answer_events(cedar, monkeypatch):
    client, bench, matter, documents = cedar
    store = bench.source_store(matter)
    wav_doc = documents["transcript"]
    wav_token = store.action_token(wav_doc)

    partial = client.get(
        f"/matters/{matter.slug}/sources/{wav_token}/transcript-segments?page=1&speaker="
    )
    assert partial.status_code == 200, partial.text
    assert partial.headers.get("cache-control") == "no-store"
    assert "I saw the operator stop the exercise" in partial.text

    # Queue + finish a synthetic answer job and verify SSE endpoint emits status succeeded event.
    conv = bench.workspace.get_conversation(matter.matter_id)
    job, _ = bench.workspace.queue_answer_job(
        matter.matter_id,
        conv.conversation_id,
        ACTOR,
        "What did the operator do?",
        "answer-request-" + "b" * 32,
    )
    claimed = bench.workspace.claim_answer_job("test-worker")
    assert claimed is not None and claimed.job_id == job.job_id
    bench.workspace.update_answer_job_stage(job.job_id, "retrieving", "Retrieving excerpts...")
    bench.workspace.finish_answer_job(job.job_id, content="Operator paused the exercise.", payload={"claims": []})

    sse = client.get(f"/matters/{matter.slug}/answer-jobs/{job.job_id}/events")
    assert sse.status_code == 200, sse.text
    assert sse.headers.get("content-type", "").startswith("text/event-stream")
    assert "event: status" in sse.text
    assert "succeeded" in sse.text


def test_courtroom_binder_v2_previews_clips_triage_and_cited_scope(cedar, monkeypatch):
    client, bench, matter, documents = cedar
    store = bench.source_store(matter)

    # Add a 2-frame TIFF exhibit + unproduced CAD reference so previews/ and triage proposals appear.
    store.malware_scan_mode = "disabled"
    tiff_doc, _ = store.store_stream("scene_scan.tiff", "image/tiff", io.BytesIO(_two_frame_tiff_bytes()))
    bench.index_document(matter, tiff_doc.document_id)
    un_cited_pdf, _ = store.store_stream(
        "patrol_narrative_memo.pdf",
        "application/pdf",
        io.BytesIO(_text_pdf_bytes("Officer requested the CAD log for the perimeter unit.")),
    )
    bench.index_document(matter, un_cited_pdf.document_id)

    # Create a 2-second bounded WAV clip on the existing WAV exhibit (Cedar PCM is 3 seconds).
    wav_doc = documents["transcript"]
    bench.workspace.create_media_clip(
        matter.matter_id,
        wav_doc.document_id,
        wav_doc.version_id,
        title="Pause Statement Clip",
        start_ms=0,
        end_ms=2000,
        actor_id=ACTOR,
    )
    save_answer(cedar, monkeypatch, ("pdf", "transcript"))

    full_resp = client.get(f"/matters/{matter.slug}/courtroom-binder")
    assert full_resp.status_code == 200, full_resp.text
    with zipfile.ZipFile(io.BytesIO(full_resp.content), "r") as zf:
        names = set(zf.namelist())
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["schema"] == COURTROOM_BINDER_SCHEMA
        assert manifest["scope"] == "all"
        assert manifest["original_source_files_included"] is True
        assert any(p.startswith("previews/") and p.endswith("_p1.png") for p in names)
        assert any(p.startswith("clips/") and p.endswith(".wav") for p in names)
        assert manifest["clip_count"] >= 1
        assert manifest["triage_proposal_count"] >= 1

        manifest_by_path = {entry["path"]: entry for entry in manifest["files"]}
        assert set(manifest_by_path) == names - {"manifest.json"}
        for member, meta in manifest_by_path.items():
            raw = zf.read(member)
            assert len(raw) == meta["bytes"]
            assert hashlib.sha256(raw).hexdigest() == meta["sha256"]

        index_html = zf.read(INDEX_MEMBER).decode("utf-8")
        assert "http://" not in index_html
        assert "https://" not in index_html
        assert 'id="evidence-stage"' in index_html
        assert 'id="triage-proposals"' in index_html
        assert "<audio " in index_html

    # ?scope=cited omits uncited documents (such as tiff_doc and un_cited_pdf).
    cited_resp = client.get(f"/matters/{matter.slug}/courtroom-binder?scope=cited")
    assert cited_resp.status_code == 200, cited_resp.text
    with zipfile.ZipFile(io.BytesIO(cited_resp.content), "r") as zf:
        cited_manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert cited_manifest["scope"] == "cited"
        cited_originals = [p for p in zf.namelist() if p.startswith("originals/")]
        assert any("Inspection_note.pdf" in p for p in cited_originals)
        assert any("Staff_recollection_recording.wav" in p for p in cited_originals)
        assert not any("scene_scan.tiff" in p for p in cited_originals)
        assert not any("patrol_narrative_memo.pdf" in p for p in cited_originals)


def test_visual_page_image_revalidates_cached_page_on_original_change(cedar):
    client, bench, matter, documents = cedar
    store = bench.source_store(matter)
    pdf_doc = documents["pdf"]
    token = store.action_token(pdf_doc)

    first = client.get(f"/matters/{matter.slug}/sources/{token}/page-image?page=1")
    assert first.status_code == 200 and first.content.startswith(b"\x89PNG\r\n\x1a\n")

    # Mutating stored bytes on disk must invalidate/reject subsequent cached reads fail-closed.
    stored_path = Path(store.source_path(pdf_doc.document_id, verify_digest=False))
    stored_path.write_bytes(b"%PDF-1.7\nmutated-bytes")

    second = client.get(f"/matters/{matter.slug}/sources/{token}/page-image?page=1")
    assert second.status_code == 409, second.text


def test_compare_note_preserves_physical_page_number_with_leading_blank_page(cedar):
    client, bench, matter, _documents = cedar
    store = bench.source_store(matter)

    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)  # Page 1: blank, no extracted text unit.
    page2 = writer.add_blank_page(width=612, height=792)  # Page 2: unit.number == 2 at ordinal 1.
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page2[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)}),
    })
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 36 740 Td (Physical page two statement.) Tj ET")
    page2[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)

    blank_lead_doc, _ = store.store_stream("leading_blank.pdf", "application/pdf", io.BytesIO(buf.getvalue()))
    bench.index_document(matter, blank_lead_doc.document_id)
    units = blank_lead_doc.parsed_units()
    assert len(units) == 1 and units[0].number == 2

    tok = store.action_token(blank_lead_doc)
    page1_cmp = client.get(f"/matters/{matter.slug}/compare?left={tok}&left_unit=1")
    assert page1_cmp.status_code == 200
    assert "Physical page two statement." not in page1_cmp.text

    cmp_resp = client.get(f"/matters/{matter.slug}/compare?left={tok}&left_unit=2")
    csrf = _extract_csrf(cmp_resp.text)
    post = client.post(
        f"/matters/{matter.slug}/compare/note",
        data={
            "csrf_token": csrf,
            "left_token": tok,
            "left_unit": "2",
            "left_version_id": _extract_hidden_input(cmp_resp.text, "left_version_id"),
            "left_source_basis": _extract_hidden_input(cmp_resp.text, "left_source_basis"),
            "right_token": _extract_hidden_input(cmp_resp.text, "right_token"),
            "right_unit": _extract_hidden_input(cmp_resp.text, "right_unit"),
            "right_version_id": _extract_hidden_input(cmp_resp.text, "right_version_id"),
            "right_source_basis": _extract_hidden_input(cmp_resp.text, "right_source_basis"),
            "title": "Physical page 2 check",
            "body": "Verify page numbering aligns.",
        },
        follow_redirects=False,
    )
    assert post.status_code == 303, post.text
    items = bench.workspace.all_notebook_items(matter.matter_id, ACTOR, include_dismissed=False)
    note = next(item for item in items if item.title == "Physical page 2 check")
    refs = bench.workspace.notebook_references(matter.matter_id, ACTOR, note.item_id)
    assert len(refs) == 1
    assert refs[0].unit_number == 2
    assert refs[0].chunk_id == "chunk-1"
    assert refs[0].support_token in bench.available_notebook_support_tokens(matter, refs)

    from case_intelligence.evidence_studio_routes import _reference_for_unit

    assert _reference_for_unit(bench, matter, store, blank_lead_doc, 1) is None


def test_courtroom_binder_streams_clips_within_remaining_byte_budget(cedar, monkeypatch):
    from case_intelligence import local_tools, media_evidence
    from case_intelligence.courtroom_binder import build_courtroom_binder_artifact
    from case_intelligence.work_product_exports import ExportArtifact, ExportProblem

    _client, bench, matter, documents = cedar
    store = bench.source_store(matter)
    wav_doc = documents["transcript"]
    docs = list(store.documents.values())

    for idx in range(1, 4):
        bench.workspace.create_media_clip(
            matter.matter_id,
            wav_doc.document_id,
            wav_doc.version_id,
            title=f"Budget Clip {idx}",
            start_ms=0,
            end_ms=1000,
            actor_id=ACTOR,
        )

    clip_size = 200_000
    rendered_calls: list[str] = []
    monkeypatch.setattr(local_tools, "resolve_binary", lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None)

    def _fake_render_clip(src_path, clip, *, has_video=False, output=None):
        rendered_calls.append(clip.clip_id)
        output.write_bytes((b"\x01\x02\x03\x04" * (clip_size // 4)))
        return output

    monkeypatch.setattr(media_evidence, "render_clip", _fake_render_clip)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("notes.txt", b"base")
    base = ExportArtifact(filename="wp.zip", media_type="application/zip", body=buf.getvalue())

    orig_bytes = sum(
        Path(store.source_path(d.document_id, verify_digest=False)).stat().st_size for d in docs
    ) + len(b"base")
    # Budget allows exactly 1 clip (~200KB), forcing failure on clip 2 without rendering clip 3.
    tight_budget = orig_bytes + clip_size + 50_000

    with pytest.raises(ExportProblem, match="offline export limit"):
        build_courtroom_binder_artifact(
            matter=matter,
            base_artifact=base,
            source_store=store,
            documents=docs,
            bench=bench,
            max_bytes=tight_budget,
        )
    assert len(rendered_calls) == 2


def test_sse_answer_events_closes_immediately_on_member_revocation(tmp_path, monkeypatch):
    import asyncio
    from fastapi.testclient import TestClient

    from case_intelligence import evidence_studio_routes
    from case_intelligence.legacy_names import LEGACY_STEM
    from tests.test_matter_management import OTHER, OWNER, _app, _create_matter, _csrf, _headers

    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    monkeypatch.setenv("CASE_INTELLIGENCE_TEST_MODE", "1")
    with TestClient(_app(tmp_path), base_url=f"https://{LEGACY_STEM}.example.test") as client:
        bench = client.app.state.workbench
        if bench.answers is not None:
            bench.answers.close()
        if bench.research is not None:
            bench.research.close()
        client.get("/matters/new", headers=_headers(OTHER))
        owner_csrf = _csrf(client.get("/matters/new", headers=_headers(OWNER)).text)
        principals = {p.provider_subject: p for p in bench.workspace.active_principals()}
        owner_p = principals[OWNER]
        other_p = principals[OTHER]
        slug = _create_matter(client, principal=OWNER, csrf_token=owner_csrf, name="SSE Revocation Matter")
        matter = bench.matter(slug, owner_p.principal_id)
        bench.workspace.add_member(matter.matter_id, other_p.principal_id, owner_p.principal_id)

        conv = bench.workspace.create_conversation(matter.matter_id, title="Initial public title")
        job, _ = bench.workspace.queue_answer_job(
            matter.matter_id,
            conv.conversation_id,
            other_p.principal_id,
            "Synthetic check?",
            "answer-request-" + "c" * 32,
        )
        bench.workspace.claim_answer_job("test-worker")

        real_sleep = asyncio.sleep
        revoked = False

        async def _revoke_on_first_sleep(_delay: float) -> None:
            nonlocal revoked
            if not revoked:
                revoked = True
                bench.workspace.revoke_member(matter.matter_id, other_p.principal_id, owner_p.principal_id)
                bench.workspace.rename_conversation(
                    matter.matter_id, conv.conversation_id, "POST_REVOCATION_SECRET_TITLE",
                    actor_id=matter.owner_id,
                    expected_updated_at=bench.workspace.get_conversation(matter.matter_id, conv.conversation_id).updated_at,
                )
                bench.workspace.update_answer_job_stage(job.job_id, "retrieving", "Post-revocation update")
            await real_sleep(0)

        monkeypatch.setattr(evidence_studio_routes.asyncio, "sleep", _revoke_on_first_sleep)
        sse = client.get(f"/matters/{slug}/answer-jobs/{job.job_id}/events", headers=_headers(OTHER))
        assert sse.status_code == 200
        assert "Initial public title" in sse.text
        assert "POST_REVOCATION_SECRET_TITLE" not in sse.text
        assert "Post-revocation update" not in sse.text

        fresh = client.get(f"/matters/{slug}/answer-jobs/{job.job_id}/events", headers=_headers(OTHER))
        assert fresh.status_code == 404


def test_clip_boundary_js_preserves_fractional_playback_ms():
    import shutil
    import subprocess

    node_bin = shutil.which("node")
    assert node_bin, "node is required to execute clip boundary JS verification"
    js_path = Path(__file__).resolve().parents[1] / "src/case_intelligence/static/case-intelligence.js"
    js_text = js_path.read_text(encoding="utf-8")
    fmt_start = js_text.index("const formatMediaTime =")
    fmt_end = js_text.index("const seekMedia =", fmt_start)
    clip_start = js_text.index("const clipStart = document.querySelector")
    clip_end = js_text.index("const pollMediaJob =", clip_start)
    snippet = js_text[fmt_start:fmt_end] + "\n" + js_text[clip_start:clip_end]

    harness = """
const vm = require("vm");
const makeEl = () => {
  const listeners = {};
  return {
    value: "",
    dataset: {},
    addEventListener: (name, fn) => { (listeners[name] = listeners[name] || []).push(fn); },
    trigger: (name, evt) => (listeners[name] || []).forEach((fn) => fn(evt || { preventDefault() {} })),
  };
};
const els = {
  "[data-clip-start]": makeEl(),
  "[data-clip-end]": makeEl(),
  "[data-clip-start-display]": makeEl(),
  "[data-clip-end-display]": makeEl(),
  "[data-set-clip-start]": makeEl(),
  "[data-set-clip-end]": makeEl(),
  "[data-clip-form]": makeEl(),
};
const mediaPlayer = { currentTime: 10.875 };
const ctx = {
  mediaPlayer,
  document: { querySelector: (sel) => els[sel] || null },
  window: { alert: (msg) => { throw new Error("unexpected alert: " + msg); } },
};
vm.runInNewContext(process.argv[1], ctx);
els["[data-set-clip-start]"].trigger("click");
mediaPlayer.currentTime = 15.250;
els["[data-set-clip-end]"].trigger("click");
els["[data-clip-form]"].trigger("submit");
if (els["[data-clip-start]"].value !== "10875") throw new Error("truncated start: " + els["[data-clip-start]"].value);
if (els["[data-clip-end]"].value !== "15250") throw new Error("truncated end: " + els["[data-clip-end]"].value);
els["[data-clip-start-display]"].value = "00:12";
els["[data-clip-start-display]"].trigger("input");
els["[data-clip-form]"].trigger("submit");
if (els["[data-clip-start]"].value !== "12000") throw new Error("manual edit lost: " + els["[data-clip-start]"].value);
console.log("CLIP_JS_OK");
"""
    proc = subprocess.run([node_bin, "-e", harness, snippet], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "CLIP_JS_OK" in proc.stdout


def test_save_triage_proposal_preserves_non_page_chunk_location(cedar):
    from case_intelligence.evidence_studio_routes import _reference_for_citation

    client, bench, matter, _documents = cedar
    store = bench.source_store(matter)
    store.malware_scan_mode = "disabled"
    chunk1_lines = [f"Synthetic administrative entry line {idx}: routine dispatch standby." for idx in range(1, 21)]
    chunk2_lines = [f"Synthetic supplemental line {idx}: perimeter sector log clear." for idx in range(21, 41)]
    chunk2_lines[4] = "Synthetic supplemental line 25: Officer activated body-worn camera during stop."
    txt_bytes = ("\n".join(chunk1_lines + chunk2_lines) + "\n").encode("utf-8")
    txt_doc, _ = store.store_stream("field_log.txt", "text/plain", io.BytesIO(txt_bytes))
    bench.index_document(matter, txt_doc.document_id)
    txt_doc = store.get(txt_doc.document_id)
    assert len(txt_doc.parsed_units()) >= 2

    triage_resp = client.get(f"/matters/{matter.slug}/triage")
    assert triage_resp.status_code == 200, triage_resp.text
    csrf = _extract_csrf(triage_resp.text)

    from case_intelligence.discovery_triage import build_discovery_triage_briefing
    from case_intelligence.workbench_assistant import WorkbenchToolBackend

    briefing = build_discovery_triage_briefing(WorkbenchToolBackend(bench, actor_id=ACTOR), matter.matter_id, limit=50)
    bwc_proposal = next(p for p in briefing.proposals if "body-worn camera" in p.title.casefold())
    assert bwc_proposal.citations
    assert bwc_proposal.citations[0]["location"] == "Lines 21–40"

    save_resp = client.post(
        f"/matters/{matter.slug}/triage/save",
        data={"csrf_token": csrf, "proposal_id": bwc_proposal.proposal_id},
        follow_redirects=False,
    )
    assert save_resp.status_code == 303, save_resp.text
    notes = bench.workspace.all_notebook_items(matter.matter_id, ACTOR, include_dismissed=False)
    saved = next(n for n in notes if n.title == bwc_proposal.title[:160])
    refs = bench.workspace.notebook_references(matter.matter_id, ACTOR, saved.item_id)
    assert len(refs) == 1
    assert refs[0].location == "Lines 21–40"
    assert "body-worn camera" in refs[0].excerpt.casefold()
    assert refs[0].excerpt_digest == txt_doc.parsed_units()[1].excerpt_digest

    # Unknown location or mismatched version must return None instead of defaulting to unit 1.
    assert _reference_for_citation(
        bench, matter, store, txt_doc, {"location": "Lines 999–1010", "source_version_id": txt_doc.version_id}
    ) is None
    assert _reference_for_citation(
        bench, matter, store, txt_doc, {"location": "Lines 21–40", "source_version_id": "stale-version"}
    ) is None


def test_visual_render_pdf_and_images_work_without_pillow(cedar, monkeypatch):
    from case_intelligence import visual_evidence
    from case_intelligence.visual_evidence import VisualEvidenceUnavailable, render_document_page

    _client, bench, matter, documents = cedar
    store = bench.source_store(matter)
    store.malware_scan_mode = "disabled"

    png_buf = io.BytesIO()
    Image.new("RGB", (180, 90), color=(30, 80, 140)).save(png_buf, format="PNG")
    png_doc, _ = store.store_stream("scene_photo.png", "image/png", io.BytesIO(png_buf.getvalue()))
    bench.index_document(matter, png_doc.document_id)

    jpg_buf = io.BytesIO()
    Image.new("RGB", (240, 120), color=(140, 70, 30)).save(jpg_buf, format="JPEG")
    jpg_doc, _ = store.store_stream("street_photo.jpg", "image/jpeg", io.BytesIO(jpg_buf.getvalue()))
    bench.index_document(matter, jpg_doc.document_id)

    def _no_pillow():
        raise VisualEvidenceUnavailable(503, "Pillow image rendering is unavailable in this environment.")

    monkeypatch.setattr(visual_evidence, "_pillow", _no_pillow)
    visual_evidence._cache_evict_document(matter.matter_id, documents["pdf"].document_id)
    visual_evidence._cache_evict_document(matter.matter_id, png_doc.document_id)
    visual_evidence._cache_evict_document(matter.matter_id, jpg_doc.document_id)

    pdf_page = render_document_page(bench, matter, store, documents["pdf"], page=1, max_edge=1200)
    assert pdf_page.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert pdf_page.width > 0 and pdf_page.height > 0

    rendered_png = render_document_page(bench, matter, store, store.get(png_doc.document_id), page=1, max_edge=1200)
    assert rendered_png.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert rendered_png.width == 180 and rendered_png.height == 90

    rendered_jpg = render_document_page(bench, matter, store, store.get(jpg_doc.document_id), page=1, max_edge=1200)
    assert rendered_jpg.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert rendered_jpg.width == 240 and rendered_jpg.height == 120

    with pytest.raises(VisualEvidenceUnavailable) as exc_info:
        visual_evidence._render_image_via_ffmpeg(b"not-a-valid-png", media_type="image/png", max_edge=800)
    assert exc_info.value.status_code == 422


def test_compare_note_rejects_stale_source_basis_after_re_ocr(cedar, monkeypatch):
    from case_intelligence import pilot_uploads

    client, bench, matter, _documents = cedar
    store = bench.source_store(matter)
    raw_pdf = _text_pdf_bytes("Vehicle was blue.")
    scan_doc, _ = store.store_stream("compare_reocr.pdf", "application/pdf", io.BytesIO(raw_pdf))
    bench.index_document(matter, scan_doc.document_id)
    tok = store.action_token(scan_doc)

    cmp_resp = client.get(f"/matters/{matter.slug}/compare?left={tok}&left_unit=1")
    assert cmp_resp.status_code == 200, cmp_resp.text
    assert "Vehicle was blue." in cmp_resp.text
    csrf = _extract_csrf(cmp_resp.text)
    stale_left_version = _extract_hidden_input(cmp_resp.text, "left_version_id")
    stale_left_basis = _extract_hidden_input(cmp_resp.text, "left_source_basis")
    right_tok = _extract_hidden_input(cmp_resp.text, "right_token")
    right_unit = _extract_hidden_input(cmp_resp.text, "right_unit")
    right_ver = _extract_hidden_input(cmp_resp.text, "right_version_id")
    right_basis = _extract_hidden_input(cmp_resp.text, "right_source_basis")

    monkeypatch.setenv("CASE_INTELLIGENCE_OCR_MODE", "expanded")
    monkeypatch.setattr(
        pilot_uploads,
        "_ocr_pdf_page",
        lambda source, page, **kwargs: pilot_uploads.PdfOcrResult("Vehicle was red.", "recognized"),
    )
    reocr_resp = client.post(
        f"/matters/{matter.slug}/sources/{tok}/re-ocr",
        data={"csrf_token": csrf, "return_to": f"/matters/{matter.slug}/compare?left={tok}"},
        follow_redirects=False,
    )
    assert reocr_resp.status_code == 303, reocr_resp.text
    updated = store.get(scan_doc.document_id)
    assert any("Vehicle was red." in u.text for u in updated.parsed_units())
    assert bench.source_note_basis(updated) != stale_left_basis

    before_notes = bench.workspace.all_notebook_items(matter.matter_id, ACTOR, include_dismissed=False)
    stale_post = client.post(
        f"/matters/{matter.slug}/compare/note",
        data={
            "csrf_token": csrf,
            "left_token": tok,
            "left_unit": "1",
            "left_version_id": stale_left_version,
            "left_source_basis": stale_left_basis,
            "right_token": right_tok,
            "right_unit": right_unit,
            "right_version_id": right_ver,
            "right_source_basis": right_basis,
            "title": "Blue vehicle observation",
            "body": "Compared blue vehicle description before re-OCR.",
        },
        follow_redirects=False,
    )
    assert stale_post.status_code == 303
    assert "error=" in (stale_post.headers.get("location") or "")
    assert bench.workspace.all_notebook_items(matter.matter_id, ACTOR, include_dismissed=False) == before_notes

    missing_basis_post = client.post(
        f"/matters/{matter.slug}/compare/note",
        data={
            "csrf_token": csrf,
            "left_token": tok,
            "left_unit": "1",
            "title": "Blue vehicle without basis",
            "body": "Missing basis must fail closed.",
        },
        follow_redirects=False,
    )
    assert missing_basis_post.status_code == 303
    assert "error=" in (missing_basis_post.headers.get("location") or "")
    assert bench.workspace.all_notebook_items(matter.matter_id, ACTOR, include_dismissed=False) == before_notes

    refreshed_cmp = client.get(f"/matters/{matter.slug}/compare?left={tok}&left_unit=1")
    fresh_post = client.post(
        f"/matters/{matter.slug}/compare/note",
        data={
            "csrf_token": _extract_csrf(refreshed_cmp.text),
            "left_token": tok,
            "left_unit": "1",
            "left_version_id": _extract_hidden_input(refreshed_cmp.text, "left_version_id"),
            "left_source_basis": _extract_hidden_input(refreshed_cmp.text, "left_source_basis"),
            "right_token": _extract_hidden_input(refreshed_cmp.text, "right_token"),
            "right_unit": _extract_hidden_input(refreshed_cmp.text, "right_unit"),
            "right_version_id": _extract_hidden_input(refreshed_cmp.text, "right_version_id"),
            "right_source_basis": _extract_hidden_input(refreshed_cmp.text, "right_source_basis"),
            "title": "Red vehicle after reload",
            "body": "Verified refreshed comparison text.",
        },
        follow_redirects=False,
    )
    assert fresh_post.status_code == 303, fresh_post.text
    assert "notice=" in (fresh_post.headers.get("location") or "")
    after_notes = bench.workspace.all_notebook_items(matter.matter_id, ACTOR, include_dismissed=False)
    assert len(after_notes) == len(before_notes) + 1


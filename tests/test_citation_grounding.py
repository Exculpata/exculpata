"""Real synthetic page coordinates, current evidence and dual-source card admission."""
from __future__ import annotations

import hashlib
import io
from urllib.parse import urlencode

import pytest
from PIL import Image, ImageChops
from pypdf import PdfWriter

from tests.test_pdf_ocr_ingestion import _image, _pdf_bytes, _raster_body
from tests.test_saved_answer_report_support import ACTOR, cedar as cedar
from tests.test_visual_evidence_studio import _extract_csrf, _text_pdf_bytes


def _citation(bench, matter, doc):
    unit = doc.parsed_units()[0]
    return bench._citation(matter, bench._candidate(matter, doc, unit, 1))


def test_unique_pdf_focus_uses_real_page_coordinates_and_does_not_pollute_render_cache(cedar):
    client, bench, matter, docs = cedar
    doc = docs["pdf"]
    cite = _citation(bench, matter, doc)
    path = f"/matters/{matter.slug}/support/{cite.support_token}/page-image"
    result = client.get(path, params={"focus": "18 psi"})
    assert result.status_code == 200
    headers = result.headers
    assert headers["X-Original-SHA256"] == doc.digest
    assert headers["X-Citation-Basis"] == "pdf"
    assert headers["X-Excerpt-Digest"] == cite.excerpt_digest
    bbox = tuple(float(x) for x in headers["X-Citation-Bbox"].split(","))
    # The synthetic first line is typeset at (36,750) in 612 x 792 pt.
    assert bbox == pytest.approx((310.78 / 612, 33.38 / 792, 342.80 / 612, 44.48 / 792), abs=.002)
    highlighted = client.get(path, params={"focus": "18 psi", "highlight": 1})
    assert highlighted.headers["X-Citation-Bbox"] == headers["X-Citation-Bbox"]
    original = Image.open(io.BytesIO(result.content)).convert("RGB")
    marked = Image.open(io.BytesIO(highlighted.content)).convert("RGB")
    changed = ImageChops.difference(original, marked).getbbox()
    assert changed is not None
    assert changed == pytest.approx(tuple(x * s for x, s in zip(bbox, original.size * 2, strict=True)), abs=4)
    assert client.get(path).content == result.content
    for ambiguous in ("the", "imaginary phrase"):
        fallback = client.get(path, params={"focus": ambiguous, "highlight": 1})
        assert fallback.headers["X-Citation-Basis"] == "page"
        assert "X-Citation-Bbox" not in fallback.headers and fallback.content == result.content
    store = bench.source_store(matter)
    other = store.action_token(docs["transcript"])
    mixed = client.get(f"/matters/{matter.slug}/sources/{other}/page-image",
                       params={"support": cite.support_token})
    assert mixed.status_code == 404


def test_real_scanned_pdf_uses_ocr_geometry_only_when_text_matches(cedar, tmp_path, monkeypatch):
    from case_intelligence import visual_evidence

    client, bench, matter, _ = cedar
    monkeypatch.setenv("CASE_INTELLIGENCE_OCR_MODE", "expanded")
    writer = PdfWriter()
    _image(writer, writer.add_blank_page(width=612, height=792), _raster_body(tmp_path, "azure gate"))
    store = bench.source_store(matter)
    doc, _ = store.store_stream("synthetic scan.pdf", "application/pdf", io.BytesIO(_pdf_bytes(writer)))
    bench.index_document(matter, doc.document_id)
    cite = _citation(bench, matter, doc)
    path = f"/matters/{matter.slug}/support/{cite.support_token}/page-image"
    result = client.get(path, params={"focus": "azure gate"})
    assert result.headers["X-Citation-Basis"] == "ocr"
    x0, y0, x1, y1 = map(float, result.headers["X-Citation-Bbox"].split(","))
    assert .11 < x0 < x1 < .32 and .18 < y0 < y1 < .23
    original = visual_evidence.resolve_binary
    monkeypatch.setattr(visual_evidence, "resolve_binary", lambda name: None if name == "tesseract" else original(name))
    page = client.get(path, params={"focus": "azure gate"})
    assert page.headers["X-Citation-Basis"] == "page"
    assert "X-Citation-Bbox" not in page.headers


def test_card_binds_two_live_sources_and_declines_digest_or_original_drift(cedar):
    client, bench, matter, docs = cedar
    left, right = (_citation(bench, matter, docs[key]) for key in ("pdf", "transcript"))
    store = bench.source_store(matter)
    base = f"/matters/{matter.slug}"
    query = urlencode(dict(left=store.action_token(docs["pdf"]), right=store.action_token(docs["transcript"]),
                           left_q="18 psi"))
    compare = client.get(f"{base}/compare?{query}")
    assert compare.text.count("data-card-pin ") == 2
    assert 'data-start-ms="500"' in compare.text
    assert "data-segment-start" in compare.text and "data-clock-receipt" not in compare.text
    partial = client.get(f"{base}/support/{left.support_token}")
    assert "data-card-pin" in partial.text and "data-cited-src" in partial.text
    entry = {
        "csrf_token": _extract_csrf(compare.text),
        "left_support": left.support_token, "left_digest": left.excerpt_digest, "left_focus": "18 psi",
        "right_support": right.support_token, "right_digest": right.excerpt_digest,
        "title": "Exercise timing", "body": "Compare the reading and the reported pause.",
    }
    path = f"{base}/compare/card"
    assert client.post(path, data={**entry, "right_digest": "a" * 64}).status_code == 409
    assert client.post(path, data={**entry, "left_focus": "unknown value"}).status_code == 409
    assert client.post(path, data={**entry, "left_focus": "8 psi"}).status_code == 409
    same = {**entry, "right_support": left.support_token, "right_digest": left.excerpt_digest}
    assert client.post(path, data=same).status_code == 409
    saved = client.post(path, data=entry)
    assert saved.status_code == 201, saved.text
    refs = bench.workspace.notebook_references(matter.matter_id, ACTOR, saved.json()["item_id"])
    assert [ref.support_token for ref in refs] == [left.support_token, right.support_token]
    assert refs[0].excerpt == "18 psi"
    assert refs[0].excerpt_digest == hashlib.sha256(left.excerpt.encode()).hexdigest()
    # Replace one byte while retaining the admitted file length.
    original = store.source_path(left.document_id)
    raw = original.read_bytes()
    original.write_bytes(b"!" + raw[1:])
    assert client.post(path, data=entry).status_code == 409
    assert client.get(f"{base}/support/{left.support_token}/page-image").status_code == 409
    assert client.get(f"{base}/support/{left.support_token}").status_code == 409
    assert len(bench.workspace.all_notebook_items(matter.matter_id, ACTOR)) == 1


def test_compare_preserves_explicit_clocks_and_links_current_triage_citation(cedar):
    client, bench, matter, _ = cedar
    store = bench.source_store(matter)
    docs = []
    for name, line in (("first", "CAD report: 2025-04-10T17:15:00Z"),
                       ("second", "Body-worn camera was activated 2025-04-10T13:15:30-04:00")):
        doc, _ = store.store_stream(f"{name}.pdf", "application/pdf", io.BytesIO(_text_pdf_bytes(line)))
        bench.index_document(matter, doc.document_id)
        docs.append(doc)
    left, right = (store.action_token(d) for d in docs)
    result = client.get(f"/matters/{matter.slug}/compare?left={left}&right={right}")
    assert 'data-delta-seconds="30"' in result.text
    assert "data-clock-receipt" in result.text and "2025-04-10T13:15:30-04:00" in result.text
    triage = client.get(f"/matters/{matter.slug}/triage")
    assert "data-evidence-drawer-link" in triage.text
    assert _citation(bench, matter, docs[1]).support_token in triage.text


def test_registered_snapshot_verifies_before_using_cached_word_coordinates(tmp_path):
    from types import SimpleNamespace

    from case_intelligence.pilot_uploads import PilotDocument
    from case_intelligence.source_locations import RegisteredSourceLocation, SourceLocationRegistry
    from case_intelligence.visual_evidence import VisualEvidenceUnavailable, measure_native_pdf_bbox, render_cited_page

    folder = tmp_path / "collection"
    folder.mkdir()
    original = folder / "synthetic.pdf"
    contents = _text_pdf_bytes("Amber notebook")
    original.write_bytes(contents)
    registry = SourceLocationRegistry((RegisteredSourceLocation("alpha", "Synthetic collection", folder),))
    item, = registry.preflight("alpha").supported
    doc = PilotDocument(
        "synthetic-report", item.display_name, "", item.media_type, item.byte_size, "ready", "", [],
        digest=hashlib.sha256(contents).hexdigest(), version_id="v1", origin="registered",
        source_location_id="alpha", relative_path=item.relative_path, stable_device=item.stable_device,
        stable_inode=item.stable_inode, stable_mtime_ns=item.stable_mtime_ns,
    )
    bench = SimpleNamespace(source_registry=registry)
    matter = SimpleNamespace(matter_id="synthetic")
    page = render_cited_page(bench, matter, None, doc, page=1, excerpt="Amber")
    assert page.bbox and page.bbox_basis == "pdf" and page.source_digest == doc.digest
    assert measure_native_pdf_bbox(contents, 1, "Amber") == page.bbox
    assert measure_native_pdf_bbox(contents, 1, "Absent") is None
    original.write_bytes(contents.replace(b"Amber", b"Other"))
    with pytest.raises(VisualEvidenceUnavailable):
        render_cited_page(bench, matter, None, doc, page=1, excerpt="Amber")


def test_visual_and_attachment_pins_preserve_original_identity(cedar, monkeypatch):
    from email.message import EmailMessage

    from case_intelligence.extended_extract import extract_email_attachments
    from case_intelligence.workbench_assistant_search import _attachment_candidate
    from case_intelligence.workbench_assistant_vision import _visual_candidate

    from case_intelligence.workspace_store import WorkspaceProblem
    from tests.test_review_tools import CleanScanner

    client, bench, matter, docs = cedar
    store = bench.source_store(matter)
    monkeypatch.setattr(store, "malware_scanner", CleanScanner())
    mail = EmailMessage()
    mail["From"] = "team@example.test"
    mail["To"] = "staff@example.test"
    mail["Subject"] = "Inventory check"
    mail.set_content("Confirm quantities against the attachment.")
    mail.add_attachment("Two boxes at the east gate.", filename="inventory.txt")
    doc, _ = store.store_stream("inventory.eml", "message/rfc822", io.BytesIO(mail.as_bytes()))
    bench.index_document(matter, doc.document_id)
    part, = extract_email_attachments(store.source_path(doc.document_id, verify_digest=True)).attachments
    attachment, _ = _attachment_candidate(matter, doc, part, 1, part.sections[0])
    left, right = (bench._citation(matter, candidate, store=store)
                   for candidate in (_visual_candidate(matter, docs["pdf"], 1), attachment))
    base = f"/matters/{matter.slug}"
    for cite in (left, right):
        opened = client.get(f"{base}/support/{cite.support_token}")
        assert opened.status_code == 200 and "data-card-pin" in opened.text
    visual = client.get(f"{base}/support/{left.support_token}/page-image")
    assert visual.status_code == 200 and "X-Citation-Bbox" not in visual.headers
    saved = client.post(f"{base}/compare/card", data={
        "csrf_token": _extract_csrf(opened.text),
        "left_support": left.support_token, "left_digest": left.excerpt_digest,
        "right_support": right.support_token, "right_digest": right.excerpt_digest,
        "title": "Check inventory",
    })
    assert saved.status_code == 201, saved.text
    refs = bench.workspace.notebook_references(matter.matter_id, ACTOR, saved.json()["item_id"])
    assert [ref.chunk_id for ref in refs] == ["img-p1", attachment.chunk_id]
    assert "inventory.txt" in refs[1].location
    comparison = client.get(f"{base}/compare", params={
        "left": store.action_token(doc), "left_support": right.support_token,
        "right": store.action_token(docs["pdf"]),
    })
    assert comparison.status_code == 200 and right.support_token in comparison.text
    assert "Two boxes at the east gate." in comparison.text
    assert "Confirm quantities against the attachment." not in comparison.text
    assert "/compare/note" not in comparison.text  # a page-number form would bind the parent email
    mixed = client.get(f"{base}/compare", params={
        "left": store.action_token(docs["pdf"]), "left_support": right.support_token,
    })
    assert mixed.status_code == 404
    assert bench.available_notebook_support_tokens(matter, refs) == {left.support_token, right.support_token}
    proposal = bench.notebook_reference_from_support(matter, right.support_token, store=store)
    for malformed in ("img-p0", "img-p2", "attachment-1-2", "attachment-01-1", "attachment-1-1-x"):
        with pytest.raises(WorkspaceProblem):
            bench.workspace.create_notebook_item(
                matter.matter_id, ACTOR, item_type="note", status="needs_review",
                title="Invalid pin", references=[{**proposal, "chunk_id": malformed}],
            )
    assert len(bench.workspace.all_notebook_items(matter.matter_id, ACTOR)) == 1
    # The synthetic image reference hashes the original, so availability must fail on drift too.
    original = store.source_path(left.document_id)
    original.write_bytes(b"!" + original.read_bytes()[1:])
    assert bench.available_notebook_support_tokens(matter, refs) == {right.support_token}
    with pytest.raises(KeyError):
        bench.notebook_reference_from_support(matter, left.support_token, store=store)

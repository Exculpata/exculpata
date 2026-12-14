"""A second trailer is evidence only if its pointer, extent and predecessor agree."""
from hashlib import sha256
import io
import json
import re
from xml.etree import ElementTree

import pytest
from pypdf import PdfWriter
from pypdf.annotations import Text

from case_intelligence import document_forensics
from tests.omega_crucible_media import document


def inspect(raw):
    from case_intelligence.pdf_revisions import revision_review

    return revision_review(raw)


def update(raw, *, annotation=None, extra=False):
    writer = PdfWriter(io.BytesIO(raw), incremental=True)
    if annotation:
        writer.add_annotation(0, Text(text=annotation, rect=(20, 25, 70, 75)))
    if extra:
        writer.add_blank_page(700, 900)
    target = io.BytesIO()
    writer.write(target)
    return target.getvalue()


def test_change_of_annotation_without_text_overwrite_stays_separate():
    first = document([["gate log"]])
    second = update(first, annotation="Check the parade")
    result = inspect(second)
    assert [row["sha256"] for row in result["revisions"]] == [sha256(s).hexdigest() for s in (first, second)]
    row, = result["findings"]
    assert row["page"] == 1 and row["annotations_changed"] and not row["text_changed"]
    assert row["before_sha256"] == sha256(first).hexdigest()
    assert row["after_sha256"] == sha256(second).hexdigest()
    assert "parade" not in json.dumps(result) and "gate log" not in json.dumps(result)


def test_added_page_has_no_prior_text_claim():
    previous = document([["entry"], ["departure"]])
    newer = update(previous, extra=True)
    result = inspect(newer)
    assert result["total_pages"] == 3
    assert [(r["page"], r["change"]) for r in result["findings"]] == [(3, "added")]


def test_pdf_chronology_follows_pointers_across_four_revisions():
    raw = None
    versions = []
    for i in range(4):
        raw = document([["common"], [f"replaced version {i}"]], previous=raw)
        versions.append(raw)
    report = inspect(raw)
    assert not report["gaps"]
    for n, (item, prefix) in enumerate(zip(report["revisions"], versions, strict=True), 1):
        assert item["revision"] == n and item["length"] == len(prefix)
        assert item["sha256"] == sha256(prefix).hexdigest() and item["pages"] == 2
        assert item["startxref"] == int(re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", prefix)[1])
    assert len(report["findings"]) == 3
    assert all(r["page"] == 2 and r["text_changed"] for r in report["findings"])
    assert "replaced version" not in json.dumps(report)


@pytest.mark.parametrize("mutation", ["trailing", "shifted", "missing", "cycle", "extra", "old_count", "previous"])
def test_unverified_trailers_do_not_create_verified_revision_deltas(mutation):
    prior = document([["version A"]])
    raw = document([["version B"]], previous=prior)
    offset = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", raw)[1]
    if mutation == "trailing":
        raw += b"not a signed trailer\n"
    if mutation == "shifted":
        raw = raw.replace(b"startxref\n" + offset, b"startxref\n" + str(int(offset) - 1).encode())
    if mutation == "missing":
        raw = raw.rsplit(b"%%EOF", 1)[0]
    if mutation == "cycle":
        raw = re.sub(rb"/Prev \d+", b"/Prev " + offset, raw)
    if mutation == "extra":
        raw += b"startxref\n" + offset + b"\n%%EOF\n"
    if mutation == "old_count":
        raw = raw.replace(b"xref\n0 7\n", b"xref\n0 3\n", 1)
    if mutation == "previous":
        raw = re.sub(rb"/Prev \d+", b"/Prev 11", raw)
    report = inspect(raw)
    assert not report["findings"] and not report["revisions"]
    assert "xref" in str(report["gaps"])


def test_embedded_matching_trailer_in_a_page_is_not_a_chain_link():
    raw = document([["startxref\n29\n%%EOF\n"], ["check tail"]])
    result = inspect(raw)
    assert not result["gaps"] and not result["findings"]
    assert len(result["revisions"]) == 1 and result["total_pages"] == 2


@pytest.mark.parametrize("color", [0, 96, 255])
def test_duplicate_word_recognized_elsewhere_does_not_explain_a_solid_cover(monkeypatch, color):
    page = ElementTree.fromstring(
        '<page width="100" height="20">'
        '<word xMin="0" yMin="0" xMax="40" yMax="20">gate</word>'
        '<word xMin="60" yMin="0" xMax="100" yMax="20">gate</word></page>'
    )
    pixels = (bytes([color]) * 40 + bytes(range(60))) * 20
    def decode(command, *args, **kwargs):
        if command == "pdftoppm":
            return b"P5\n100 20\n255\n" + pixels
        return b"gate"

    monkeypatch.setattr(document_forensics, "decode", decode)
    leads = []
    document_forensics._compare_page(b"placeholder", 23, page, leads)
    row, = leads
    assert row["bbox"] == [0, 0, 40, 20] and row["page"] == 23
    assert "gate" not in json.dumps(row)


def test_inventory_is_windowed_and_failed_page_does_not_hide_the_tail(monkeypatch):
    seen = []

    def decoder(command, args, raw, **options):
        assert command == "pdftotext"
        low, high = int(args[args.index("-f") + 1]), int(args[args.index("-l") + 1])
        assert high - low < 24
        seen.append((low, high))
        if low <= 39 <= high:
            raise ValueError("Unreadable data on page 39")
        return (b"<html><body><doc>" + b'<page width="48" height="64"><word>gate</word></page>' *
                (high - low + 1) + b"</doc></body></html>")

    checked, extracted, gaps = [], [], []
    monkeypatch.setattr(document_forensics, "decode", decoder)
    monkeypatch.setattr(document_forensics, "_compare_page", lambda raw, n, page, findings: checked.append(n))
    coverage = document_forensics.pdf_review(b"", [], gaps, total=231,
        collect=lambda n, page: extracted.append((n, page is not None)))
    assert checked == [n for n in range(1, 232) if n != 39]
    assert extracted == [(n, n != 39) for n in range(1, 232)]
    assert "page_39_inventory_unavailable" in gaps
    assert coverage["inspected_pages"] == 230 and coverage["total_pages"] == 231
    assert coverage["unreadable_pages"] == [39] and len(seen) > 10


def test_admission_bound_is_accounted_for_even_if_first_page_is_blank(monkeypatch):
    def decoder(command, args, raw, **options):
        low, high = int(args[args.index("-f") + 1]), int(args[args.index("-l") + 1])
        return (b"<html><body><doc>" + b'<page width="48" height="64"/>' *
                (high - low + 1) + b"</doc></body></html>")

    gaps = []
    monkeypatch.setattr(document_forensics, "decode", decoder)
    coverage = document_forensics.pdf_review(b"", [], gaps, total=923)
    assert coverage["inspected_pages"] == 500 and coverage["capped_pages"] == 423
    assert coverage["total_pages"] == 923 and "pdf_page_budget_from_501" in gaps
    assert "page_1_no_native_text" in gaps and "page_500_no_native_text" in gaps


def test_real_batch_keeps_the_empty_and_covered_frames(monkeypatch):
    from case_intelligence.forensic_process_helper import decode

    calls = []
    def observed(binary, *args, **kwargs):
        calls.append(binary)
        return decode(binary, *args, **kwargs)

    monkeypatch.setattr(document_forensics, "decode", observed)
    raw = document([["Early witness"], ["Obscured phrase"], [""], ["Late witness"]], cover=2)
    findings, gaps = [], []
    coverage = document_forensics.pdf_review(raw, findings, gaps, total=4)
    assert coverage["compared_pages"] == 3 and coverage["inspected_pages"] == 4
    assert "page_3_no_native_text" in gaps
    assert [r["page"] for r in findings if r["kind"] == "obscured_text"] == [2]
    assert "Obscured" not in json.dumps(findings)
    assert calls.count("pdftoppm") == calls.count("tesseract") == 1

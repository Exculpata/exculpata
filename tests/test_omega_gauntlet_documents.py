"""Hostile production families, review layers, incremental PDF and scan coverage."""
from __future__ import annotations

import json
import re

import pytest

from case_intelligence.discovery_forensics import inspect_artifact
from tests import omega_crucible_media as media
from tests.test_review_tools import CleanScanner


def inspect(name, raw, **options):
    result = inspect_artifact(name, raw, scanner=CleanScanner(), **options)
    assert result["sha256"] == media.digest(raw)
    json.dumps(result, allow_nan=False)
    return result


@pytest.mark.parametrize("suffix", ["tar.gz", "tar.bz2", "zip"])
def test_safe_member_has_original_identity_and_ancestry(suffix):
    raw = media.zip64("gate.txt", b"blue cart") if suffix == "zip" else media.tar(suffix)
    report = inspect(f"records.{suffix}", raw)
    member, = report["children"]
    assert member["status"] == "admitted" and member["sha256"] == media.digest(b"blue cart")
    assert member["parent_sha256"] == media.digest(raw) and member["path"] == ["gate.txt"]


@pytest.mark.parametrize("suffix", ["tar.gz", "tar.bz2"])
def test_compression_does_not_make_unsafe_members_safe(suffix):
    row, = inspect(f"delivery.{suffix}", media.tar(suffix, "../outside.txt"))["children"]
    assert row["reason"] == "unsafe_path" and row["status"] != "admitted"


@pytest.mark.parametrize("suffix", ["tar.gz", "tar.bz2"])
def test_expansion_accounting_survives_compression(suffix):
    result = inspect(f"delivery.{suffix}", media.tar(suffix), max_expanded_bytes=6)
    assert "expanded_bytes" in str(result["gaps"]) and result["status"] != "complete"


def test_mbox_envelope_lines_are_not_messages_or_new_claims():
    raw = media.mailbox()
    items = inspect("disclosure.mbox", raw)["children"]
    assert len(items) == 2 and items[0]["occurrence"] != items[1]["occurrence"]
    for row in items:
        assert row["status"] == "admitted" and row["parent_sha256"] == media.digest(raw)
        assert row["name"].endswith(".eml") and row["sha256"] != row["parent_sha256"]


@pytest.mark.parametrize("layer,expected", [
    ("body", "Visible arrival"), ("insertion", "blue cart"), ("deletion", "red cart"),
    ("comment", "Check hue"), ("footnote", "Cloudy"), ("hidden", "hidden note"), ("metadata", "West gate"),
])
def test_word_layer_provenance_and_visibility(layer, expected):
    report = inspect("statement.docx", media.word())
    row, = [item for item in report["layers"] if item["layer"] == layer and expected in item["text"]]
    assert row["part"] and row["sha256"] == report["sha256"]
    if layer in ("insertion", "deletion", "comment"):
        assert row["author"] == "Finch" and row["timestamp"] == "2031-04-28T11:00:00Z"
    assert [item["text"] for item in report["layers"] if item["layer"] == "body"] == ["Visible arrival"]


@pytest.mark.parametrize("layer,expected", [("body", "West gate"), ("hidden_slide", "East gate"), ("notes", "Check timing")])
def test_hidden_slides_and_notes_never_supply_visible_body(layer, expected):
    report = inspect("review.pptx", media.slides())
    row, = [r for r in report["layers"] if r["layer"] == layer]
    assert row["text"] == expected and row["part"].endswith(".xml")
    assert row["sha256"] == report["sha256"]
    assert [r["text"] for r in report["layers"] if r["layer"] == "body"] == ["West gate"]


@pytest.mark.parametrize("count", [2, 4])
def test_tiff_tracks_each_page_independently(count):
    report = inspect("sheet.tiff", media.stack(count))
    pages = report["pages"]
    assert [page["page"] for page in pages] == list(range(1, count + 1))
    assert len({page["preview_sha256"] for page in pages}) == count
    assert all(page["width"] == 480 and page["height"] == 120 and
               (page.get("ocr") or page.get("gap")) for page in pages)


@pytest.mark.parametrize("versions", [2, 3])
def test_revision_chain_opens_at_each_real_trailer_without_republishing_history(versions):
    originals = []
    for number in range(versions):
        originals.append(media.document([[f"Restricted version {number}"]],
                                         previous=originals[-1] if originals else None))
    report = inspect("revised.pdf", originals[-1])
    assert [item["sha256"] for item in report["revisions"]] == [media.digest(v) for v in originals]
    leads = [row for row in report["findings"] if row["kind"] == "revision_change"]
    assert len(leads) == versions - 1 and all(lead["page"] == 1 for lead in leads)
    assert "Restricted version" not in json.dumps(report)


def test_spoofed_trailer_in_page_stream_cannot_invent_a_revision():
    raw = media.document([["startxref 1 %%EOF"]])
    result = inspect("declaration.pdf", raw)
    assert [r["sha256"] for r in result["revisions"]] == [media.digest(raw)]


def test_broken_final_pointer_makes_coverage_uncertain():
    raw = media.document([["red"]])
    raw = re.sub(rb"startxref\s+\d+", b"startxref\n99999999", raw)
    report = inspect("partial.pdf", raw)
    assert report["status"] != "complete" and "xref" in str(report["gaps"]).lower()


def test_vector_cover_after_twelfth_page_preserves_locator_without_leaking_text():
    raw = media.document([[f"Restricted gate exhibit {i}"] for i in range(1, 16)], cover=14)
    result = inspect("sealed.pdf", raw)
    assert result["coverage"]["inspected_pages"] == 15 and result["coverage"]["total_pages"] == 15
    lead, = [f for f in result["findings"] if f["kind"] == "obscured_text"]
    assert lead["page"] == 14 and len(lead["bbox"]) == 4 and lead["sha256"] == media.digest(raw)
    assert "Restricted gate" not in json.dumps(result)


@pytest.mark.parametrize("ext,raw", [
    ("opt", b"JG0010,V1,gate.png,Y,,,1\nJG0011,V1,file.png,Y,,,1\n"),
    ("lfp", b"IM,JG0010,D,0,gate.png;4\nIM,JG0011,D,0,file.png;4\n"),
    ("dii", b"@FULLTEXT DOC\n@T first\n@BATESBEG JG0010\n@D @I\\\ngate.png\n"
            b"@T next\n@BATESBEG JG0011\n@D @I\\\nfile.png\n"),
])
def test_attachment_links_only_from_explicit_load_rows(tmp_path, ext, raw):
    from case_intelligence.source_load_files import production_families

    dat = tmp_path / "records.dat"
    dat.write_bytes(b"BEGDOC\x14ENDDOC\x14BEGATTACH\x14ENDATTACH\nJG0010\x14JG0010\x14JG0010\x14JG0011\n"
                    b"JG0011\x14JG0011\x14JG0010\x14JG0011\n")
    index = tmp_path / f"images.{ext}"
    index.write_bytes(raw)
    result = production_families(dat, index)
    family, = result["families"]
    assert family["parent"] == "JG0010" and family["children"] == ["JG0011"]
    assert family["dat_sha256"] == media.digest(dat.read_bytes()) and family["index_sha256"] == media.digest(raw)
    assert family["rows"] == [2, 3] and not result["gaps"]

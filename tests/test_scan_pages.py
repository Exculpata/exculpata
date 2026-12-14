"""Per-frame recognition and bounded previews of hostile TIFF originals."""
from hashlib import sha256
from io import BytesIO
import struct

import pytest
from PIL import Image

from case_intelligence.discovery_forensics import inspect_artifact
from case_intelligence.extended_extract import extract_image
from case_intelligence.modules.discovery_review.tiff_preview import render_tiff_frame_bytes
from tests.omega_crucible_media import stack
from tests.test_discovery_compiler import admit, linked as linked


def review(raw):
    return inspect_artifact("scan.tif", raw, scan_required=False)


def test_frame_preview_matches_what_the_reviewer_can_open():
    raw = stack(3)
    result = review(raw)
    assert result["coverage"]["total_pages"] == 3 == result["coverage"]["inspected_pages"]
    for n, row in enumerate(result["pages"], 1):
        png, count = render_tiff_frame_bytes(raw, frame=n)
        assert count == 3 and row["sha256"] == sha256(raw).hexdigest()
        assert row["preview_sha256"] == sha256(png).hexdigest()
        assert row["ocr"] and row["recognition"] == "machine reading"
        assert row["page"] == n


def test_blank_second_frame_does_not_shift_the_third_page(tmp_path):
    image = Image.open(BytesIO(stack(3)))
    first = image.copy()
    image.seek(2)
    out = tmp_path / "set.tiff"
    first.save(out, format="TIFF", save_all=True,
               append_images=[Image.new("L", (480, 120), 255), image.copy()])
    report = review(out.read_bytes())
    assert report["pages"][1]["gap"] and any("page_2" in gap for gap in report["gaps"])
    sections, count = extract_image(out, "image/tiff")
    assert count == 3 and [s.number for s in sections] == [1, 3]
    assert all(str(s.number) in s.label for s in sections)


def test_cyclic_frame_pointer_cannot_be_certified_as_one_page():
    raw = bytearray(stack(2))
    start = struct.unpack_from("<I", raw, 4)[0]
    count = struct.unpack_from("<H", raw, start)[0]
    struct.pack_into("<I", raw, start + 2 + 12 * count, start)
    report = review(bytes(raw))
    assert report["status"] != "complete"
    assert any("frame" in issue for issue in report["gaps"])
    assert not report.get("pages")


def test_unknown_truncated_frame_cannot_supply_a_partial_first_preview():
    report = review(stack(3)[:-42])
    assert report["status"] != "complete"
    assert report["gaps"] and not any(r.get("ocr") for r in report.get("pages", []))
    assert any("frame" in gap for gap in report["gaps"])


def test_discovery_ocr_references_a_single_original_frame(linked):
    client, backend, matter, _ = linked
    doc = admit(backend, matter, "scan.tiff", stack(3), media_type="image/tiff")
    assert doc.page_count == 3
    units = list(doc.iter_parsed_units())
    assert [r.number for r in units] == [1, 2, 3]
    assert [r.location_label for r in units] == [f"Frame {n} · OCR" for n in range(1, 4)]
    token = backend.bench.source_store(matter).action_token(doc)
    path = f"/matters/{matter.slug}/sources/{token}"
    response = client.get(path + "/forensics")
    assert response.status_code == 200 and "Frame 3" in response.text
    report = client.get(path + "/forensics", headers={"Accept": "application/json"}).json()
    assert report["pages"][2]["ocr"] == units[2].text
    assert client.get(path + "/page-image?page=3").content.startswith(b"\x89PNG")


@pytest.mark.parametrize("suffix,mime,kind", [
    ("xml", "application/xml", "MOBILE"),
    ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation", "PPTX"),
])
def test_catalog_filters_project_formats_on_existing_storage(linked, suffix, mime, kind):
    from tests.omega_crucible_case import mobile
    from tests.omega_crucible_media import slides

    _, backend, matter, _ = linked
    doc = admit(backend, matter, f"delivery.{suffix}", mobile("xml") if suffix == "xml" else slides(), media_type=mime)
    library = backend.bench.source_library(matter, view="list", kind=kind)
    assert library.kind == kind
    assert [(item.document_id, item.kind) for item in library.items] == [(doc.document_id, kind)]
    assert library.type_counts[kind] == 1
    plain = backend.bench.source_library(matter, view="list", kind="TXT")
    assert doc.document_id not in {item.document_id for item in plain.items}

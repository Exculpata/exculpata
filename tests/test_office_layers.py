"""Visibility is shared by direct review, search and original replay."""
from io import BytesIO
from zipfile import ZipFile

import pytest

from case_intelligence.discovery_forensics import inspect_artifact
from case_intelligence.docx_extract_helper import _sections
from case_intelligence.proof_extraction import iter_native_units
from tests.omega_crucible_media import slides, word
from tests.test_discovery_compiler import admit, linked as linked

_WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def replace(raw, parts):
    out = BytesIO()
    with ZipFile(BytesIO(raw)) as src, ZipFile(out, "w") as dst:
        for name in src.namelist():
            if name not in parts:
                dst.writestr(name, src.read(name))
        for name, value in parts.items():
            dst.writestr(name, value)
    return out.getvalue()


def document(content):
    return f'<w:document xmlns:w="{_WORD}"><w:body><w:p>{content}</w:p></w:body></w:document>'.encode()


@pytest.mark.parametrize("fragment", [
    '<w:ins><w:r><w:t>new</w:t></w:r></w:ins>',
    '<w:moveFrom><w:r><w:t>original</w:t></w:r></w:moveFrom>',
    '<w:moveTo><w:r><w:t>moved</w:t></w:r></w:moveTo>',
    '<w:r><w:rPr><w:vanish/></w:rPr><w:t>invisible</w:t></w:r>',
    '<w:r><w:rPr><w:webHidden w:val="1"/></w:rPr><w:t>offline</w:t></w:r>',
    '<w:r><w:rPr><w:specVanish/></w:rPr><w:t>mark</w:t></w:r>',
    '<w:del><w:r><w:t>alternative encoding</w:t></w:r></w:del>',
    '<w:ins><w:r><w:rPr><w:vanish/></w:rPr><w:t>nested</w:t></w:r></w:ins>',
])
def test_unaccepted_changes_do_not_appear_in_body(fragment):
    xml = document('<w:r><w:rPr><w:vanish w:val="0"/></w:rPr><w:t>visible</w:t></w:r>' + fragment)
    assert _sections(xml) == [{"section_number": 1, "text": "visible"}]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_native_docx_rejects_internal_entity_expansion(encoding):
    xml = document("<w:r><w:t>&gate;</w:t></w:r>").decode()
    with pytest.raises(ValueError):
        _sections(('<!DOCTYPE document [<!ENTITY gate "active">]>' + xml).encode(encoding))


def test_hidden_inherited_style_and_deleted_fields_are_excluded():
    styles = (f'<w:styles xmlns:w="{_WORD}"><w:style w:styleId="Base">'
              '<w:rPr><w:vanish/></w:rPr></w:style><w:style w:styleId="Extra">'
              '<w:basedOn w:val="Base"/></w:style></w:styles>')
    body = document('<w:r><w:rPr><w:rStyle w:val="Extra"/></w:rPr><w:t>gate</w:t></w:r>'
                    '<w:r><w:delText>red</w:delText><w:instrText>CODE</w:instrText></w:r>')
    raw = replace(word(), {"word/styles.xml": styles, "word/document.xml": body})
    result = inspect_artifact("memo.docx", raw, scan_required=False)
    assert not any(r["layer"] == "body" for r in result["layers"])
    assert {r["layer"]: r["text"] for r in result["layers"] if r["part"] == "word/document.xml"} == {
        "hidden": "gate", "deletion": "red", "field": "CODE",
    }


def test_slide_order_and_omitted_slide_follow_presentation_membership():
    ns = "http://schemas.openxmlformats.org"
    target = f"{ns}/officeDocument/2006/relationships"
    listing = (f'<p:presentation xmlns:p="{ns}/presentationml/2006/main" xmlns:r="{target}">'
               '<p:sldIdLst><p:sldId r:id="view"/></p:sldIdLst></p:presentation>')
    relations = (f'<Relationships xmlns="{ns}/package/2006/relationships">'
                 f'<Relationship Id="view" Type="{target}/slide" Target="slides/slide3.xml"/>'
                 f'<Relationship Id="web" Type="{target}/slide" TargetMode="External" '
                 'Target="https://records.invalid/example"/></Relationships>')
    with ZipFile(BytesIO(slides())) as archive:
        extra = archive.read("ppt/slides/slide1.xml").replace(b"West gate", b"Cart")
    raw = replace(slides(), {"ppt/presentation.xml": listing, "ppt/_rels/presentation.xml.rels": relations,
                            "ppt/slides/slide3.xml": extra})
    report = inspect_artifact("deck.pptx", raw, scan_required=False)
    assert [r["text"] for r in report["layers"] if r["layer"] == "body"] == ["Cart"]
    assert any(r["text"] == "West gate" and r["layer"] == "unlisted_slide" for r in report["layers"])
    assert any("external" in issue for issue in report["gaps"])


@pytest.mark.parametrize("suffix,generate,kind,expected,other", [
    ("docx", word, "wordprocessingml.document", "Visible arrival", "blue cart"),
    ("pptx", slides, "presentationml.presentation", "West gate", "East gate"),
])
def test_office_review_does_not_relabel_private_layers_as_searchable(linked, suffix, generate, kind, expected, other):
    from case_intelligence.case_assistant_tools import MatterToolRuntime

    client, backend, matter, _ = linked
    raw = generate()
    mime = "application/vnd.openxmlformats-officedocument." + kind
    doc = admit(backend, matter, f"delivery.{suffix}", raw, media_type=mime)
    units = [(item.number, item.text) for item in doc.iter_parsed_units()]
    assert units == [(1, expected)]
    assert backend.bench.exact_search(matter, f'"{expected}"').total == 1
    assert backend.bench.exact_search(matter, f'"{other}"').total == 0
    evidence = dict(source_name=doc.display_name, media_type=doc.media_type, original_sha256=doc.digest,
                    units=len(units), page_count=doc.page_count)
    assert list(iter_native_units(evidence, raw)) == units
    runtime = MatterToolRuntime(matter.matter_id, backend.actor_id, backend)
    report = runtime.invoke("inspect_artifact", {"document_id": doc.document_id})
    assert any(r["layer"] != "body" and r["text"] == other for r in report["layers"])
    assert all(r["sha256"] == doc.digest and r["locator"] for r in report["layers"])
    store = backend.bench.source_store(matter)
    url = f"/matters/{matter.slug}/sources/{store.action_token(doc)}"
    assert url + "/forensics" in client.get(url).text
    assert other in client.get(url + "/forensics").text

"""Exercise the same synthetic uploads through search, citation and media locators."""
import re

from tests.test_saved_answer_report_support import cedar  # noqa: F401


def test_measured_pdf_and_same_matter_support(cedar):  # noqa: F811
    client, bench, matter, documents = cedar
    document = documents["pdf"]
    unit = document.parsed_units()[0]
    root = f"/matters/{matter.slug}/evidence/"
    source = root + bench.source_store(matter).action_token(document)
    start = unit.text.index("18 psi")
    response = client.get(source, params={"unit": 1, "start": start, "end": start + 6})
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    assert "data:image/png;base64," in response.text
    # The synthetic page is 612 points wide, with this phrase at x=310.78.
    assert re.search(r'<mark [^>]*left:50\.\d+%', response.text)
    assert "<mark>18 psi</mark>" in response.text
    assert document.digest in response.text and unit.excerpt_digest in response.text
    token = bench._support_token(bench._candidate(matter, document, unit, 1))
    assert client.get(root + token).status_code == 200
    assert client.get(source + "?unit=2").status_code == 404
    other = client.post("/matters", data={"name": "Synthetic unrelated matter"}, follow_redirects=False)
    assert other.headers["location"].endswith("/home")
    other_root = other.headers["location"].removesuffix("/home")
    assert client.get(other_root + "/evidence/" + token).status_code == 404
    path = bench.source_store(matter).source_path(document.document_id)
    path.write_bytes(b"x" * document.size)
    assert client.get(root + token).status_code == 409
    assert bench._active_matter_response_count(matter.matter_id) == 0


def test_transcript_pins_the_displayed_revision(cedar):  # noqa: F811
    client, bench, matter, documents = cedar
    document = documents["transcript"]
    unit = document.parsed_units()[0]
    token = bench._support_token(bench._candidate(matter, document, unit, 1))
    url = f"/matters/{matter.slug}/evidence/{token}"
    page = client.get(url)
    assert page.status_code == 200
    assert 'data-start-ms="500"' in page.text and "audio" in page.text
    assert f'name="excerpt_digest" value="{unit.excerpt_digest}"' in page.text
    assert client.get(url, params={"digest": "a" * 64}).status_code == 409
    assert bench._active_matter_response_count(matter.matter_id) == 0

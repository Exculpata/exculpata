"""Exact previews keep the full reader and the scope-bound citation together."""
import html
import re
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_saved_answer_report_support import cedar as cedar


@pytest.mark.parametrize("term", ["gauge", "replacement"])
def test_exact_result_exposes_bound_passage_without_copying_query(cedar, term):
    client, bench, matter, _documents = cedar
    root = f"/matters/{matter.slug}"
    path = root + "/exact-search"
    response = client.get(path, params={"q": term})
    assert response.status_code == 200
    assert 'class="find-location"' in response.text
    links = re.findall(r'<a data-evidence-drawer-link href="([^"]+)"', response.text)
    assert links
    for link in links:
        parsed = urlsplit(html.unescape(link))
        assert parsed.path == root and term not in parsed.query
        params = parse_qs(parsed.query)
        token = params["support"][0]
        assert params["entity_return_to"] == [path]
        assert term in " ".join(bench.support(matter, token).lines)
        partial = client.get(root + "/support/" + token, params={"entity_return_to": path})
        assert partial.status_code == 200
        assert f"return_to={root}%3Fsupport%3D{token}" in partial.text
        reader = re.search(r'class="support-header-open" href="([^"]+)"', partial.text)
        assert reader
        assert parse_qs(urlsplit(html.unescape(reader[1])).query)["entity_return_to"] == [path]
        assert client.get(root + "/support/" + "0"*40).status_code == 404


def test_parent_email_body_coverage_does_not_deny_separate_attachment_search(tmp_path):
    from case_intelligence.extended_extract import extract_email
    from tests.test_email_attachment_coverage import generated_email

    source = tmp_path / "synthetic.eml"
    source.write_bytes(generated_email("text"))
    inventory, body, *_ = extract_email(source)
    assert "Attachment: notes.txt" in inventory.text
    assert "Attachment contents were not processed or searched as part of the parent message" in inventory.text
    assert "separate" in inventory.text and "search" in inventory.text
    assert "ParentBodyCanary" in body.text and "AttachmentOnlyCanary" not in body.text


@pytest.mark.parametrize("metadata,autoplay", [(True, True), (True, False), (False, False), (False, True)])
def test_direct_recording_link_seeks_even_with_closed_drawer(metadata, autoplay):
    import subprocess
    from pathlib import Path

    script = Path(__file__).parents[1] / "src/case_intelligence/static/evidence-studio.js"
    harness = r"""
const assert = require("node:assert/strict");
let playing = 0;
const drawer = {classList: {contains: () => false}, addEventListener(){}, contains: () => false};
const player = {isConnected: true, duration: 20, readyState: Number(process.argv[2]), currentTime: 0,
  play() {playing++;}, addEventListener(name, action){this[name] = action;}};
const playButton = {addEventListener(name, action){this[name] = action;}};
const section = {dataset:{startMs: "4177", autoplay: process.argv[3]},
  querySelector: selector => selector === "[data-support-play]" ? playButton : player};
global.document = {
  querySelector: selector => selector === "[data-evidence-studio-drawer]" ? drawer : null,
  querySelectorAll: selector => selector === "[data-support-media]" ? [section] : [],
  addEventListener(){},
};
global.window = {location: new URL("https://synthetic.invalid/matters/m-01"), addEventListener(){}};
require(process.argv[1]);
if (!player.readyState) {
  assert.equal(playing, 0);
  player.readyState = 1;
  player.loadedmetadata();
}
assert.equal(player.currentTime, 4.177);
const expected = Number(process.argv[3] === "true");
assert.equal(playing, expected);
player.currentTime = 9;
playButton.click();
assert.equal(player.currentTime, 4.177);
assert.equal(playing, expected + 1);
player.isConnected = false;
playButton.click();
assert.equal(playing, expected + 1);
"""
    check = subprocess.run(["node", "-e", harness, str(script), str(int(metadata)), str(autoplay).lower()],
                           timeout=10, capture_output=True, text=True)
    assert not check.returncode, check.stderr[:2000]

"""Admission, cumulative expansion, strict framing and member occurrence checks."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
import pytest

from case_intelligence.discovery_forensics import inspect_artifact, materialize_child
from case_intelligence.upload_contracts import EXTENDED_SOURCE_SUFFIXES
from case_intelligence.workbench import create_workbench_app
from tests import omega_crucible_media as media
from tests.test_discovery_forensics import ACTOR, _matter
from tests.test_review_tools import CleanScanner


def test_upload_preflight_and_security_checks_match_server_for_all_extended_formats():
    root = Path(__file__).parents[1] / "src/case_intelligence"
    script = (root / "static/upload-plan.js").read_text()
    types = EXTENDED_SOURCE_SUFFIXES | {".xml", ".html", ".sqlite", ".gz", ".bz2", ".mbox", ".pptx"}
    program = script + """
const assert = require('node:assert/strict');
const plan = createUploadPlan({maximumUploadItems:2,maximumUploadFileBytes:5000});
for(const suffix of """ + json.dumps(sorted(types)) + """) {
  const name = "delivery.tar" + suffix.toUpperCase();
  assert.equal(plan.validateSelectedFiles([{name,size:135}]),135);
  assert.equal(plan.requiresSecurityCheck(name),true);
  assert.equal(plan.requiresSecurityCheck(name, "disabled"),false);
}
assert.throws(()=>plan.validateSelectedFiles([{name:"unrecognized.xyz",size:1}]));
"""
    completed = subprocess.run(["node", "-e", program], capture_output=True, text=True, timeout=15)
    assert completed.returncode == 0, completed.stderr
    picker = (root / "templates/workbench_upload.html").read_text()
    assert all(suffix + "," in picker for suffix in types)


@pytest.mark.parametrize("suffix,mime", [
    ("tar.gz", "application/gzip"), ("tar.bz2", "application/x-bzip2"), ("mbox", "application/mbox"),
    ("zip", "application/zip"),
])
def test_verified_occurrences_remain_separate_from_searchable_sources(tmp_path, suffix, mime):
    raw = (media.mailbox() if suffix == "mbox" else
           media.zip64("ledger.txt", b"gate") if suffix == "zip" else media.tar(suffix))
    app = create_workbench_app(tmp_path / "case", auth_mode="test", malware_scanner=CleanScanner())
    with TestClient(app) as client:
        slug = _matter(client)
        root = f"/matters/{slug}"
        uploaded = client.post(root + "/uploads", files={"files": ("delivery." + suffix, raw, mime)})
        assert uploaded.status_code == 200
        bench = app.state.workbench
        case = bench.matter(slug, ACTOR)
        store = bench.source_store(case)
        doc, = store.documents.values()
        assert doc.digest == media.digest(raw) and not doc.parsed_units()
        assert bench.workspace.matter_readiness(case.matter_id).searchable_count == 0
        path = f"{root}/sources/{store.action_token(doc)}"
        assert client.get(path + "/content").status_code == 404
        assert "Inspect original and attachments" in client.get(path).text
        report = client.get(path + "/forensics", headers={"Accept": "application/json"}).json()
        assert report["children"]
        for row in report["children"]:
            reread, original = materialize_child(store, doc, row["occurrence"])
            assert reread["sha256"] == sha256(original).hexdigest() == row["sha256"]
            if suffix == "mbox":
                assert original.startswith(b"From:") and b">From gate." in original
                assert not original.startswith(b"From clerk")
        added = client.post(path + "/forensics/import", data={"occurrence": report["children"][0]["occurrence"]})
        assert added.status_code == 200 and len(store.documents) == 2


@pytest.mark.parametrize("suffix", ["tar.gz", "tar.bz2"])
@pytest.mark.parametrize("damage", ["concatenated", "truncated", "trailing", "bomb", "not_tar"])
def test_rejects_extra_streams_and_unbounded_inflation(suffix, damage):
    import bz2
    import gzip
    compress = gzip.compress if suffix.endswith(".gz") else bz2.compress
    value = media.tar(suffix)
    raw = {"concatenated": value * 2, "truncated": value[:-3], "trailing": value + b"unchecked",
           "bomb": media.tar(suffix, data=b"A" * 1_000_000), "not_tar": compress(bytes(2048))}[damage]
    report = inspect_artifact("safe." + suffix, raw, scanner=CleanScanner())
    assert report["gaps"] and not any(r["status"] == "admitted" for r in report["children"])


def test_nested_expansion_and_sibling_share_one_budget():
    from zipfile import ZipFile

    stream = BytesIO()
    nested = media.tar("tar.gz")
    with ZipFile(stream, "w") as archive:
        archive.writestr("delivery.tar.gz", nested)
        archive.writestr("other.txt", b"gate")
    report = inspect_artifact("bundle.zip", stream.getvalue(), scanner=CleanScanner(),
                              max_expanded_bytes=len(nested) + 10240 + len(b"blue cart"))
    inside, leaf, other = report["children"]
    assert leaf["parent_occurrence"] == inside["occurrence"]
    assert leaf["status"] == "admitted" and other["reason"] == "expanded_bytes"


def test_mbox_does_not_merge_a_damaged_boundary_into_the_previous_message():
    raw = media.mailbox().replace(b">From gate.", b"From broken")
    report = inspect_artifact("messages.mbox", raw, scanner=CleanScanner())
    assert report["gaps"] and report["status"] != "complete"
    assert all(row["status"] != "admitted" for row in report["children"])


def test_tar_requires_both_end_blocks_before_releasing_a_child(tmp_path):
    import gzip
    from case_intelligence.pilot_uploads import PilotStore, UploadProblem

    raw = gzip.decompress(media.tar("tar.gz"))[:1536]
    store = PilotStore(tmp_path / "files", malware_scanner=CleanScanner(), malware_scan_mode="extended")
    with pytest.raises(UploadProblem):
        store.store_stream("truncated.tar", "application/x-tar", BytesIO(raw))
    assert not store.documents

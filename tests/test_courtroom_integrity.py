"""Synthetic custody and presentation checks on the extracted courtroom artifact."""
from __future__ import annotations

import hashlib
import io
import json
import zipfile

from tests.test_saved_answer_report_support import ACTOR, cedar  # noqa: F401
from tests.test_visual_evidence_studio import _extract_csrf, _extract_hidden_input


def test_deck_binds_page_and_exact_transcript_clip_to_current_originals(cedar, tmp_path):
    client, bench, matter, docs = cedar
    store = bench.source_store(matter)
    base = f"/matters/{matter.slug}"
    left = store.action_token(docs["pdf"])
    right = store.action_token(docs["transcript"])
    comparison = client.get(f"{base}/compare?left={left}&right={right}")
    data = {name: _extract_hidden_input(comparison.text, name)
            for name in ("left_source_basis", "right_source_basis", "left_version_id", "right_version_id")}
    saved = client.post(f"{base}/compare/note", data={
        **data, "left_token": left, "right_token": right, "left_unit": "1", "right_unit": "1",
        "csrf_token": _extract_csrf(comparison.text), "title": "Gauge </script><script>bad()</script>",
        "body": "Compare the readings to the recording.",
    }, follow_redirects=False)
    assert saved.status_code == 303
    response = client.get(f"{base}/courtroom-binder")
    assert response.status_code == 200, response.text
    folder = tmp_path / "extracted"
    with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
        bundle.extractall(folder)
    raw = (folder / "manifest.json").read_bytes()
    digest = response.headers["X-Courtroom-Manifest-SHA256"]
    assert digest == hashlib.sha256(raw).hexdigest()
    manifest = json.loads(raw)
    slide = next(s for s in manifest["deck"] if s["title"].startswith("Gauge"))
    assert slide["status"] == "needs_review"
    page, recording = slide["panels"]
    assert page["document_id"] == docs["pdf"].document_id
    assert (folder / page["path"]).read_bytes().startswith(b"\x89PNG")
    assert recording["document_id"] == docs["transcript"].document_id
    assert recording["start_ms"] == 500 and recording["end_ms"] == 2500
    assert (folder / recording["path"]).read_bytes().startswith(b"RIFF")
    html = (folder / "index.html").read_text()
    assert "<script>bad()" not in html
    assert "crypto.subtle.digest" in html and "requestFullscreen" in html
    assert "connect-src 'none'" in html and "webkitdirectory" in html
    from case_intelligence.courtroom_integrity import verify_courtroom_binder
    assert verify_courtroom_binder(folder, expected_sha256=digest)
    assert not verify_courtroom_binder(folder, expected_sha256="0" * 64)
    for path in (page["path"], recording["path"], "index.html", "manifest.json"):
        target = folder / path
        original = target.read_bytes()
        target.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        assert not verify_courtroom_binder(folder)
        target.write_bytes(original)
    target = folder / page["path"]
    other = tmp_path / "other"
    target.rename(other)
    target.symlink_to(other)
    assert not verify_courtroom_binder(folder)


def test_binder_rechecks_live_membership_after_packaging(cedar, monkeypatch):
    from case_intelligence import courtroom_binder
    client, bench, matter, _docs = cedar
    original = courtroom_binder.build_courtroom_binder_artifact

    def revoked(*args, **kwargs):
        artifact = original(*args, **kwargs)

        def deny(matter_id, actor):
            assert (matter_id, actor) == (matter.matter_id, ACTOR)
            raise KeyError(matter_id)

        monkeypatch.setattr(bench.workspace, "membership", deny)
        return artifact

    monkeypatch.setattr(courtroom_binder, "build_courtroom_binder_artifact", revoked)
    response = client.get(f"/matters/{matter.slug}/courtroom-binder")
    assert response.status_code == 404
    assert b"Pump Cedar" not in response.content and not response.content.startswith(b"PK")

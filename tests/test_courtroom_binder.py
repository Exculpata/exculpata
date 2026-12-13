"""Synthetic PDF, recording and offline chain-of-integrity tests."""
import base64
import hashlib
import io
import json
import subprocess
import sys
import zipfile

from fastapi.testclient import TestClient

from case_intelligence.generation import UnavailableGenerator
from case_intelligence.workbench import create_workbench_app
from tests.test_assistant_passage_save import seed
from tests.test_identity_membership_audit import _login
from tests.test_saved_answer_report_support import ACTOR, cedar, edit_transcript  # noqa: F401


def passage(bench, matter, document):
    unit = document.parsed_units()[0]
    token = bench._support_token(bench._candidate(matter, document, unit, 1))
    return f"/matters/{matter.slug}/notebook/from-support/{token}", {"excerpt_digest": unit.excerpt_digest, "document_id": document.document_id}


def test_verified_pins_export_complete_source_passages_and_verify_offline(cedar, tmp_path):  # noqa: F811
    client, bench, matter, documents = cedar
    download = f"/matters/{matter.slug}/notebook/export?format=binder"
    assert client.get(download).status_code == 409
    for doc in documents.values():
        path, data = passage(bench, matter, doc)
        result = client.post(path + "?pin=1", data=data)
        assert result.status_code == 200 and result.json()["pinned"]
        assert not client.post(path + "?pin=1", data=data).json()["created"]
    notes = bench.workspace.all_notebook_items(matter.matter_id, ACTOR)
    assert len(notes) == 2 and all(n.is_pinned and n.status == "needs_review" for n in notes)
    bench.workspace.create_notebook_item(matter.matter_id, ACTOR, title="Private work product",
                                         item_type="note", status="needs_review", pinned=True)
    result = client.get(download)
    assert result.status_code == 200 and "no-store" in result.headers["cache-control"]
    digest = hashlib.sha256(result.content)
    assert result.headers["content-digest"] == f"sha-256=:{base64.b64encode(digest.digest()).decode()}:"
    assert bench._active_matter_response_count(matter.matter_id) == 0
    saved = tmp_path / "binder.zip"
    saved.write_bytes(result.content)
    with zipfile.ZipFile(saved) as archive:
        sections = json.loads(archive.read("proof.json"))["passages"]
        assert len(sections) == 2
        for entry in sections:
            doc = documents["transcript" if entry["kind"] == "transcript" else "pdf"]
            assert entry["excerpt"] == doc.parsed_units()[0].text
            assert entry["source_sha256"] == doc.digest
            assert entry["excerpt_digest"] == hashlib.sha256(entry["excerpt"].encode()).hexdigest()
            if entry["kind"] == "transcript":
                assert (entry["start_ms"], entry["end_ms"]) == (500, 2500)
                assert "0.500–2.500 s" in archive.read("index.html").decode()
        assert all(b"Private work product" not in archive.read(name) for name in archive.namelist())
        verifier = tmp_path / "verify.py"
        verifier.write_bytes(archive.read("verify.py"))
        changed = tmp_path / "changed.zip"
        with zipfile.ZipFile(changed, "w") as other:
            for name in archive.namelist():
                other.writestr(name, archive.read(name) + (b"!" if name == "index.html" else b""))
    for path, args, expected in ((saved, ["--sha256", digest.hexdigest()], 0),
                                 (saved, ["--sha256", "a" * 64], 1),
                                 (saved, ["--sha256", ""], 1), (changed, [], 1)):
        check = subprocess.run([sys.executable, "-I", str(verifier), str(path), *args], timeout=10)
        assert check.returncode == expected


def test_binder_rejects_unbound_changed_and_cross_matter_proof(cedar):  # noqa: F811
    client, bench, matter, documents = cedar
    path, data = passage(bench, matter, documents["transcript"])
    assert client.post(path + "?pin=1").status_code == 409
    assert client.post(path + "?pin=1", data={"excerpt_digest": "c" * 64}).status_code == 409
    assert client.post(path + "?pin=1", data={**data, "document_id": documents["pdf"].document_id}).status_code == 409
    other = client.post("/matters", data={"name": "Synthetic other matter"}, follow_redirects=False)
    slug = other.headers["location"].split("/")[2]
    assert client.post(path.replace(matter.slug, slug) + "?pin=1", data=data).status_code == 409
    assert client.post(path, follow_redirects=False).status_code == 303
    assert client.post(path + "?pin=1", data=data).json()["pinned"]
    assert len(bench.workspace.all_notebook_items(matter.matter_id, ACTOR)) == 1
    for doc in documents.values():
        path, data = passage(bench, matter, doc)
        source = bench.source_store(matter).source_path(doc.document_id)
        source.write_bytes(b"x" * source.stat().st_size)
        assert client.post(path + "?pin=1", data=data).status_code == 409
    result = client.get(f"/matters/{matter.slug}/notebook/export?format=binder")
    assert result.status_code == 409 and not zipfile.is_zipfile(io.BytesIO(result.content))


def test_correction_preserves_legacy_note_and_pins_only_the_new_text(cedar):  # noqa: F811
    client, bench, matter, documents = cedar
    path, original = passage(bench, matter, documents["transcript"])
    pin = path + "?pin=1"
    token = path.split("/")[-1]
    download = f"/matters/{matter.slug}/notebook/export?format=binder"
    reference = bench.notebook_reference_from_support(matter, token)
    legacy, _ = bench.workspace.create_notebook_item(
        matter.matter_id, ACTOR, item_type="note", status="confirmed", origin="citation",
        dedupe_key=f"support:{token}", references=(reference,), title="Earlier words", body="Counsel's note")
    assert client.post(pin, data=original).json()["item_id"] == legacy.item_id
    revised = edit_transcript(cedar)
    refused = client.post(pin, data=original)
    assert refused.status_code == 409 and "Reopen the current source" in refused.json()["detail"]
    stale = client.get(download)
    assert stale.status_code == 409 and "unpin changed or unavailable passages" in stale.text
    old = bench.workspace.notebook_item(matter.matter_id, ACTOR, legacy.item_id)
    bench.workspace.update_notebook_item(matter.matter_id, ACTOR, old.item_id, expected_updated_at=old.updated_at,
        item_type=old.item_type, status=old.status, title=old.title, body=old.body, pinned=False)
    current_path, fresh = passage(bench, matter, bench.source_store(matter).get(original["document_id"]))
    assert current_path == path and original != fresh
    assert client.post(pin, data=fresh).json()["created"]
    assert not client.post(pin, data=fresh).json()["created"]
    assert bench.workspace.notebook_item(matter.matter_id, ACTOR, old.item_id).body == legacy.body
    notebook = client.get(f"/matters/{matter.slug}/notebook").text
    assert "source unavailable or changed" in notebook and fresh["excerpt_digest"] in notebook
    with zipfile.ZipFile(io.BytesIO(client.get(download).content)) as archive:
        section, = json.loads(archive.read("proof.json"))["passages"]
        assert revised in section["excerpt"] and section["status"] == "needs_review"


def test_pin_requires_live_membership_csrf_and_respects_dismissal(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    app = create_workbench_app(tmp_path / "runtime", generator=UnavailableGenerator(), auth_mode="preview")
    with TestClient(app) as client:
        _, csrf = _login(client, "taylor-morgan")
        bench = app.state.workbench
        matter, _, _, doc, _ = seed(bench)
        path, data = passage(bench, matter, doc)
        pin = path + "?pin=1"
        download = f"/matters/{matter.slug}/notebook/export?format=binder"
        assert client.post(pin, data=data).status_code == 403
        data["csrf_token"] = csrf
        assert client.post(path, data=data, follow_redirects=False).status_code == 303
        item, = bench.workspace.all_notebook_items(matter.matter_id, ACTOR)
        assert item.is_pinned and client.get(download).status_code == 200
        bench.workspace.set_notebook_item_status(matter.matter_id, ACTOR, item.item_id,
            "dismissed", expected_updated_at=item.updated_at)
        assert client.post(pin, data=data).status_code == 409
        assert client.get(download).status_code == 409
        bench.workspace.revoke_member(matter.matter_id, ACTOR, "synthetic-dock-owner")
        assert client.post(pin, data=data).status_code in (403, 404)
        assert client.get(download).status_code == 404

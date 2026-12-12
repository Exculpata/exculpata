"""Real attributed statements, role migration, stale edits and authorized exports."""
import io
import sqlite3
import zipfile

from fastapi.testclient import TestClient
import pytest

from case_intelligence.source_roles import SourceRoleService
from case_intelligence.workspace_store import WorkspaceStore
from case_intelligence.workbench_assistant import WorkbenchToolBackend
from tests.test_source_role_workflow import ACTOR, application
from tests.test_visual_evidence_studio import _text_pdf_bytes


@pytest.fixture
def linked(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    with TestClient(application(tmp_path / "runtime")) as client:
        bench = client.app.state.workbench
        matter = bench.create_matter("Synthetic trial preparation", "", ACTOR)
        store = bench.source_store(matter)
        backend = WorkbenchToolBackend(bench, ACTOR)
        mid = matter.matter_id
        citations = []
        for name, role, body in (
            ("charge", "charging_document",
             "Count 1 | Presence | A red van arrived.\nCount 2 | Transfer | A wire was received."),
            ("call", "discovery_production", "A red van arrived."),
            ("statement", "discovery_production", "I saw a blue van."),
            ("background", "defense_background", "Private hypothesis."),
        ):
            pdf = name == "statement"
            data = _text_pdf_bytes(body) if pdf else body.encode()
            doc, _ = store.store_stream(name + (".pdf" if pdf else ".txt"),
                                        "application/pdf" if pdf else "text/plain", io.BytesIO(data))
            bench._ensure_source_organizations(matter, store)
            bench.index_document(matter, doc.document_id)
            assert doc.state == "ready"
            SourceRoleService(bench.workspace).update(
                mid, ACTOR, store.action_token(doc), source_role=role,
                expected_revision=0, request_id="trial-role",
            )
            citations.append(backend._unit_citation(matter, store, doc, 1, next(doc.iter_parsed_units())))
        charge, call, statement, background = citations
        svc = bench.assertion_service(matter)
        entity = svc.entities.create(mid, ACTOR, display_name="Observer")
        event = svc.create(mid, ACTOR, title="Count 1 | Presence", statement="Compare the gate.",
                           record_type="event", attributed_to="Charge", support=charge.support_token,
                           roles=[dict(entity_id=entity["entity_id"], expected_revision=1, role="witness")])
        for index, cite in enumerate((call, statement, background), 1):
            event = svc.attach(mid, ACTOR, event["assertion_id"], expected_revision=event["revision"],
                               attributed_to=f"Observer | 2026-09-0{index}T01:00:00Z", support=cite.support_token,
                               stance="supporting" if cite == call else "competing")
        yield client, backend, matter, citations


def get_review(client, matter):
    response = client.get(f"/matters/{matter.slug}/trial-review", headers={"Accept": "application/json"})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert "Private hypothesis" not in response.text
    return response.json()


def test_live_matrix_drift_and_edits(linked):
    client, backend, matter, citations = linked
    from case_intelligence.trial_theory import build_trial_review
    path = f"/matters/{matter.slug}/trial-review"
    assert "A red van arrived." in client.get(path).text
    review = get_review(client, matter)
    first, second = review["matrix"]
    assert len(first["supporting"]) == len(first["competing"]) == 1
    assert not second["supporting"] and not second["competing"]
    assert review["changes"][0]["second"]["bbox"]
    payload = dict(expected_revision=first["revision"], assessment="contested")
    target = path + "/elements/" + first["element_id"]
    assert client.post(target, data=payload).status_code == 200
    assert client.post(target, data=payload).status_code == 409
    assert get_review(client, matter)["matrix"][0]["assessment"] == "contested"
    chapter, = review["chapters"]
    target = path + "/chapters/" + chapter["chapter_id"]
    edit = dict(expected_revision=chapter["revision"], question="You recall the gate?", index=0)
    assert client.post(target, data=edit).status_code == 200
    assert client.post(target, data=edit).status_code == 409
    result = build_trial_review(backend, matter.matter_id, theory="No van arrived.")
    assert result["stress"]["branches"] and "You recall the gate?" not in str(result)
    assert build_trial_review(backend, matter.matter_id, document_ids=frozenset())["matrix"] == []
    scoped = build_trial_review(backend, matter.matter_id, document_ids=frozenset(
        [citations[0].document_id, citations[1].document_id]))
    assert not scoped["changes"] and not scoped["matrix"][0]["competing"]
    assert "You recall the gate?" in client.get(target + ".md").text
    with zipfile.ZipFile(io.BytesIO(client.get(target + ".docx").content)) as doc:
        assert b"You recall the gate?" in doc.read("word/document.xml")


def test_reclassified_evidence_cannot_replay_or_accept_stale_edits(linked):
    client, backend, matter, citations = linked
    review = get_review(client, matter)
    path = f"/matters/{matter.slug}/trial-review"
    chapter = review["chapters"][0]
    record = review["matrix"][0]
    store = backend.bench.source_store(matter)
    token = store.action_token(store.get(citations[2].document_id))
    response = client.put(f"/matters/{matter.slug}/sources/{token}/role",
                          json=dict(source_role="defense_background", expected_revision=1))
    assert response.status_code == 200
    assert not get_review(client, matter)["chapters"]
    assert client.get(path + "/chapters/" + chapter["chapter_id"] + ".md").status_code == 404
    assert client.post(path + "/elements/" + record["element_id"],
                       data=dict(expected_revision=record["revision"], assessment="verified")).status_code == 409


def test_edited_chapter_survives_clean_sqlite_restore(linked, tmp_path):
    client, backend, matter, _ = linked
    chapter = get_review(client, matter)["chapters"][0]
    path = f"/matters/{matter.slug}/trial-review/chapters/" + chapter["chapter_id"]
    assert client.post(path, data=dict(expected_revision=chapter["revision"], question="Your account?", index=1)).status_code == 200
    workspace = backend.bench.workspace
    snapshot = tmp_path / "restored.db"
    with workspace._lock, sqlite3.connect(snapshot) as target:
        workspace.connection.backup(target)
    restored = WorkspaceStore(snapshot)
    try:
        assert restored.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not list(restored.connection.execute("PRAGMA foreign_key_check"))
        assert restored.connection.execute(
            "SELECT body FROM workbench_trial_review WHERE matter_id=? AND object_id=?",
            (matter.matter_id, chapter["chapter_id"]),
        ).fetchone()[0] == "Your account?"
    finally:
        restored.close()

"""Synthetic source promotion with nonmember review and interrupted admission."""
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from case_intelligence import forensics_routes
from case_intelligence.legacy_names import LEGACY_STEM
from tests.test_case_lifecycle import setup as setup
from tests.test_matter_management import ADMIN, OTHER, OWNER, _app, _create_matter, _csrf, _headers, _principal_id


@pytest.mark.parametrize("access", ["ordinary-override", "admitted-override", "revoked", "revoked-during-unpack"])
def test_member_import_checks_write_access_before_and_after_unpack(tmp_path, monkeypatch, access):
    # Exercise the extracted handler when an upstream guard has admitted administrator review.
    if access == "admitted-override":
        install = forensics_routes.install_forensics_routes

        def admit_review(app, *, authorized_matter, **bindings):
            def admit(request, slug):
                return authorized_matter(request, slug, allow_administrator_write=True)
            install(app, authorized_matter=admit, **bindings)

        monkeypatch.setattr(forensics_routes, "install_forensics_routes", admit_review)

    app = _app(tmp_path)
    with TestClient(app, base_url=f"https://{LEGACY_STEM}.example.test") as client:
        token = _csrf(client.get("/matters/new", headers=_headers(OWNER)).text)
        slug = _create_matter(client, principal=OWNER, csrf_token=token, name="Synthetic child promotion")
        bench = app.state.workbench
        matter = bench.matter(slug, _principal_id(client, OWNER))
        store = bench.source_store(matter)
        document, _ = store.store_stream("test.txt", "text/plain", BytesIO(b"Synthetic reference"))
        path = f"/matters/{slug}/sources/{store.action_token(document)}/forensics/import"

        actor = ADMIN if access.endswith("override") else OTHER
        client.get("/auth/login", headers=_headers(actor))
        csrf = _csrf(client.get("/matters/new", headers=_headers(actor)).text)
        if actor == OTHER:
            member = _principal_id(client, OTHER)
            bench.workspace.add_member(matter.matter_id, member, matter.owner_id)
            lookup = store.get_by_action_token

            def resolve(action):
                resolved = lookup(action)
                if access == "revoked":
                    bench.workspace.revoke_member(matter.matter_id, member, matter.owner_id)
                return resolved

            monkeypatch.setattr(store, "get_by_action_token", resolve)

        opened = []

        def unpack(source, parent, occurrence):
            opened.append(occurrence)
            if access == "revoked-during-unpack":
                bench.workspace.revoke_member(matter.matter_id, member, matter.owner_id)
            return {"name": "child.txt", "status": "admitted"}, b"Synthetic child"

        monkeypatch.setattr(forensics_routes, "materialize_child", unpack)
        result = client.post(path, headers=_headers(actor), data={"csrf_token": csrf, "occurrence": "a" * 64})
        assert opened == (["a" * 64] if access == "revoked-during-unpack" else [])
        assert result.status_code == (403 if actor == ADMIN else 404)
        assert set(store.documents) == {document.document_id}


@pytest.mark.parametrize("kind", ["conversation", "finding"])
def test_shared_edit_rejects_stale_and_missing_displayed_revision(tmp_path, kind):
    from datetime import datetime

    from tests.test_source_role_workflow import ACTOR, application

    with TestClient(application(tmp_path), follow_redirects=False) as client:
        bench = client.app.state.workbench
        store = bench.workspace
        matter = bench.create_matter("Synthetic displayed decision", "", ACTOR)
        path = f"/matters/{matter.slug}"
        if kind == "conversation":
            record = store.get_conversation(matter.matter_id)
            endpoint = f"{path}/conversations/{record.conversation_id}/rename"
            first, stale = {"title": "Reviewed title"}, {"title": "Superseded title"}
        else:
            files = [("files", (name, words, "text/plain")) for name, words in (
                ("first.txt", b"Officer Jane Smith was at Main Street on August 14, 2026."),
                ("second.txt", b"Officer Jane Smith was not at Main Street on August 14, 2026."),
            )]
            assert client.post(path + "/uploads", files=files).status_code == 303
            path += "/analysis"
            assert client.post(path + "/refresh").status_code == 303
            record = next(item for item in store.review_findings(matter.matter_id) if item.kind == "contradiction")
            endpoint = f"{path}/findings/{record.finding_id}/status"
            first, stale = {"status": "confirmed"}, {"status": "dismissed"}
        displayed = client.get(path).text
        store._clock = lambda: datetime.fromisoformat(record.updated_at)
        revision = {"expected_updated_at": record.updated_at}
        assert client.post(endpoint, data=first | revision).status_code == 303
        if kind == "conversation":
            store.append_message(matter.matter_id, record.conversation_id, "user", "Synthetic follow-up.")
        else:
            assert client.post(path + "/refresh").status_code == 303
        assert client.post(endpoint, data=stale | revision).status_code == 409
        assert client.post(endpoint, data=stale).status_code in {409, 422}
        assert f'name="expected_updated_at" value="{record.updated_at}"' in displayed
        if kind == "conversation":
            assert store.get_conversation(matter.matter_id).title == first["title"]
        else:
            assert next(item for item in store.review_findings(matter.matter_id)
                        if item.finding_id == record.finding_id).status == first["status"]


def test_conversation_rename_rechecks_revocation_at_write(tmp_path, monkeypatch):
    from tests.test_source_role_workflow import ACTOR, application

    with TestClient(application(tmp_path), follow_redirects=False) as client:
        bench = client.app.state.workbench
        store = bench.workspace
        owner = store.upsert_principal("test", "creator", "Creator", "creator").principal_id
        matter = bench.create_matter("Synthetic title", "", owner)
        store.add_member(matter.matter_id, ACTOR, owner)
        before = store.get_conversation(matter.matter_id)
        save = store.rename_conversation

        def revoke_then_save(*args, **kwargs):
            store.revoke_member(matter.matter_id, ACTOR, owner)
            return save(*args, **kwargs)

        monkeypatch.setattr(store, "rename_conversation", revoke_then_save)
        response = client.post(f"/matters/{matter.slug}/conversations/{before.conversation_id}/rename",
                               data={"title": "Late edit", "expected_updated_at": before.updated_at})
        assert store.get_conversation(matter.matter_id) == before
        assert response.status_code == 404


@pytest.mark.parametrize("operation", ["create", "pin", "archive", "restore", "delete"])
def test_conversation_mutations_admit_actor_in_own_write_transaction(setup, operation, monkeypatch):
    from contextlib import closing

    from case_intelligence.workspace_store import WorkspaceStore
    from tests.fixture_write import fixture_write
    from tests.test_case_lifecycle import MEMBER, OWNER as CREATOR

    store, matter, _ = setup
    key = matter.matter_id
    conversation = store.get_conversation(key)
    cid = conversation.conversation_id
    if operation == "restore":
        store.archive_conversation(key, cid, CREATOR)
    before = store.conversation_summaries(key)
    now = store._now

    with closing(WorkspaceStore(store.path)) as second:
        def revoke_before_write():
            if operation == "delete":
                with fixture_write(second) as connection:
                    connection.execute("UPDATE workbench_principal SET active=0 WHERE principal_id=?", (CREATOR,))
            else:
                second.revoke_member(key, MEMBER, CREATOR)
            return now()

        monkeypatch.setattr(store, "_now", revoke_before_write)
        with pytest.raises(KeyError):
            if operation == "create":
                store.create_conversation(key, actor_id=MEMBER)
            elif operation == "pin":
                store.set_conversation_pinned(key, cid, MEMBER, True)
            elif operation == "archive":
                store.archive_conversation(key, cid, MEMBER)
            elif operation == "restore":
                store.restore_conversation(key, cid, MEMBER)
            else:
                store.delete_conversation(key, cid, CREATOR, confirmed_title=conversation.title, acknowledged=True)
        assert store.conversation_summaries(key) == before


def test_automatic_title_change_invalidates_an_open_rename_form(setup):
    from case_intelligence.workspace_store import WorkspaceProblem

    store, matter, _ = setup
    before = store.get_conversation(matter.matter_id)
    store.queue_answer_job(matter.matter_id, before.conversation_id, matter.owner_id,
                           "Synthetic question", "answer-request-" + "a" * 32)
    after = store.get_conversation(matter.matter_id)
    assert before.title != after.title
    assert before.updated_at != after.updated_at
    with pytest.raises(WorkspaceProblem, match="changed"):
        store.rename_conversation(matter.matter_id, before.conversation_id, "Old form",
                                  actor_id=matter.owner_id, expected_updated_at=before.updated_at)

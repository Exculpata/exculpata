"""Exercise resumable upload transitions with independent authority changes on 1b66016."""
from contextlib import closing

from fastapi.testclient import TestClient
import pytest

from case_intelligence.generation import UnavailableGenerator
from case_intelligence.workbench import create_workbench_app
from case_intelligence.workspace_store import WorkspaceProblem, WorkspaceStore
from tests.test_intake_receipt_http import ACTOR, descriptor, put
from tests.test_singularity_gauntlet_authority_chaos import team as team


def _pending(store, matter, actor):
    session, (item,) = store.create_upload_session(
        matter.matter_id, actor, "Synthetic upload",
        [dict(display_name="note.txt", relative_path="note.txt", media_type="text/plain", expected_size=7)],
    )
    return matter.matter_id, actor, session.upload_session_id, item.upload_item_id


@pytest.mark.parametrize("finish", [False, True], ids=["offset", "finish"])
def test_lost_membership_blocks_upload_commit_and_preserves_cleanup(team, finish):
    store, matter, _, actor = team
    key = _pending(store, matter, actor)
    if finish:
        store.set_upload_item_offset(*key, 0, 7)
    previous = store.upload_item(*key)
    with closing(WorkspaceStore(store.path)) as peer:
        peer.revoke_member(matter.matter_id, actor, matter.owner_id)
        with pytest.raises(KeyError):
            if finish:
                store.finish_upload_item(*key, "a" * 32)
            else:
                store.set_upload_item_offset(*key, 0, 7)
        assert not store.connection.in_transaction
        assert peer.upload_item(*key) == previous
        assert not peer.source_organizations(matter.matter_id)
        assert peer.ingest_job(matter.matter_id, "a" * 32) is None
        assert peer.cancel_upload_session(*key[:3])[0].state == "cancelled"


def test_queued_item_cannot_be_rebound_or_downgraded_by_late_failure(team):
    store, matter, _, actor = team
    key = _pending(store, matter, actor)
    store.set_upload_item_offset(*key, 0, 7)
    first = store.finish_upload_item(*key, "a" * 32)
    assert store.finish_upload_item(*key, "a" * 32) == first
    with pytest.raises(WorkspaceProblem):
        store.finish_upload_item(*key, "b" * 32)
    store.fail_upload_item(*key, "Late failure")
    assert store.upload_session_record(*key[:3]).state == "complete"


def test_cancelled_session_cannot_be_downgraded_by_late_failure(team):
    store, matter, _, actor = team
    key = _pending(store, matter, actor)
    store.cancel_upload_session(*key[:3])
    store.fail_upload_item(*key, "Late failure")
    assert store.upload_session_record(*key[:3]).state == "cancelled"


@pytest.mark.parametrize("finalize", [False, True], ids=["chunk", "scan"])
def test_live_revocation_stops_staging_or_publication(tmp_path, monkeypatch, finalize):
    app = create_workbench_app(tmp_path, generator=UnavailableGenerator(), auth_mode="test",
                               background_ingestion=True, ingestion_workers=1)
    with TestClient(app) as client:
        bench = client.app.state.workbench
        owner = bench.workspace.upsert_principal("test", "create", "Owner", "create").principal_id
        matter = bench.create_matter("Synthetic staging", "", owner)
        bench.workspace.add_member(matter.matter_id, ACTOR, owner)
        body = b"Generated review note"
        response = client.post(f"/matters/{matter.slug}/upload-sessions",
                               json={"files": [descriptor("note.txt", len(body))]})
        assert response.status_code == 201, response.text
        item, = response.json()["items"]
        store = bench.source_store(matter)
        with closing(WorkspaceStore(bench.workspace.path)) as peer:
            def revoke(*args, **kwargs):
                peer.revoke_member(matter.matter_id, ACTOR, owner)

            if finalize:
                put(client, item, body)
                monkeypatch.setattr(store, "_scan_staged", revoke)
                response = client.post(item["finalize_url"])
            else:
                monkeypatch.setattr(bench, "ensure_upload_write_capacity", revoke)
                response = client.put(item["chunk_url"], content=body, headers={"X-Upload-Offset": "0"})
            assert not store.documents
            if not finalize:
                assert not list(store.incoming.iterdir())
            assert response.status_code == 404

"""Observe actual response bytes and lease lifetimes outside the middleware buffer."""
import asyncio
from contextlib import closing

from fastapi.testclient import TestClient
import pytest

from case_intelligence.workspace_store import WorkspaceStore
from tests.test_full_text_reports_integration import completed_text_run
from tests.test_full_text_response_lifecycle import asgi_download
from tests.test_report_review_basis import workspace as workspace
from tests.test_source_role_workflow import ACTOR, application


@pytest.mark.parametrize("ledger", [False, True], ids=["dossier", "ledger"])
def test_lease_survives_outer_final_send(workspace, ledger):
    client, bench, matter = workspace
    path = f"/matters/{matter.slug}/dossier"
    if ledger:
        run, _ = completed_text_run(bench, matter, ["Synthetic delivery check."])
        path = f"/matters/{matter.slug}/full-review/{run.run_id}/text/export"
    observed = []

    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200
        elif message["type"] == "http.response.body" and not message.get("more_body"):
            # The inner response has finished writing to Starlette's buffer.
            # Hold the external send open while it runs its own cleanup.
            await asyncio.sleep(0.1)
            observed.append(bench._active_matter_response_count(matter.matter_id))

    asyncio.run(asgi_download(client.app, path, send_hook=send))
    assert observed == [1]
    assert bench._active_matter_response_count(matter.matter_id) == 0


def test_revocation_after_headers_stops_dossier_bytes(tmp_path):
    with TestClient(application(tmp_path)) as client:
        bench = client.app.state.workbench
        owner = bench.workspace.upsert_principal("test", "creator", "Creator", "creator").principal_id
        matter = bench.create_matter("Synthetic protected delivery", "", owner)
        bench.workspace.add_member(matter.matter_id, ACTOR, owner)
        statuses, payloads = [], []
        with closing(WorkspaceStore(bench.workspace.path)) as second:
            async def send(message):
                if message["type"] == "http.response.start":
                    statuses.append(message["status"])
                    second.revoke_member(matter.matter_id, ACTOR, owner)
                elif message.get("body"):
                    payloads.append(message["body"])

            try:
                asyncio.run(asgi_download(client.app, f"/matters/{matter.slug}/dossier", send_hook=send))
            except ConnectionAbortedError:
                pass
        assert statuses == [200]
        denials = [event.actor_principal_id for event in bench.workspace.audit_events()
                   if event.action == "matter.access" and event.outcome == "denied"]
        assert denials == [ACTOR]
        assert not payloads
        assert bench._active_matter_response_count(matter.matter_id) == 0


def test_failed_header_send_releases_dossier_lease(workspace):
    client, bench, matter = workspace

    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200
            raise OSError("Synthetic send failure")

    with pytest.raises(OSError):
        asyncio.run(asgi_download(client.app, f"/matters/{matter.slug}/dossier", send_hook=send))
    assert bench._active_matter_response_count(matter.matter_id) == 0

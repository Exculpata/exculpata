"""Adversarial trial preparation with distinct users, connections and worker attempts."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
from threading import Barrier
import zipfile

from fastapi.testclient import TestClient
import pytest

from case_intelligence.store_records import ReviewDecisionConflict
from case_intelligence.workflow_jobs import ReviewDecisionResult
from case_intelligence.workspace_store import WorkspaceProblem, WorkspaceStore
from tests.test_matter_management import OWNER, OTHER, _app, _create_matter, _csrf, _headers
from tests.test_visual_evidence_studio import _text_pdf_bytes


MARKER = "LarkspurEvidence724"


@pytest.fixture
def team(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE_INTELLIGENCE_STORAGE_RESERVE_GIB", "0")
    app = _app(tmp_path)
    with TestClient(app, base_url="https://testserver") as owner, closing(
        TestClient(app, base_url="https://testserver")
    ) as peer:
        bench = app.state.workbench
        bench.full_review.close()
        csrf = _csrf(owner.get("/matters/new", headers=_headers(OWNER)).text)
        slug = _create_matter(owner, principal=OWNER, csrf_token=csrf, name="Synthetic gate logs")
        peer_csrf = _csrf(peer.get("/matters/new", headers=_headers(OTHER)).text)
        other_slug = _create_matter(
            peer, principal=OTHER, csrf_token=peer_csrf, name="Synthetic separate matter"
        )
        matter = bench.workspace.get_active_matter(slug)
        other = bench.workspace.get_active_matter(other_slug)
        assert matter.owner_id != other.owner_id
        source = bench.source_store(matter)
        doc, _ = source.store_stream(
            "gate.pdf", "application/pdf", io.BytesIO(_text_pdf_bytes(
                f"{MARKER} The gate receipt records a second arrival."
            ))
        )
        bench.index_document(matter, doc.document_id)
        citation, = bench.search(matter, MARKER)
        assert citation.source_version_id == doc.version_id and MARKER in citation.excerpt
        assert bench._current_workflow_citation(matter, citation) == citation
        yield peer, bench, matter, other, citation


def _review(bench, matter, citation):
    workspace = bench.workspace
    _, version = workspace.create_review_criterion(
        matter.matter_id, matter.owner_id, title="Gate activity",
        instructions="Include records of a second arrival.",
    )
    run = workspace.queue_review_run(
        matter.matter_id, matter.owner_id, version.criterion_version_id, run_kind="full"
    )
    worker = workspace.claim_review_run("synthetic-gate-worker")
    assert worker is not None and worker.run_id == run.run_id
    pending = workspace.next_review_decision(run.run_id)
    bench._record_review_decision(worker, pending, ReviewDecisionResult(
        "included", "Receipt mentions arrival.", [bench._workflow_citation_payload(citation)]
    ))
    shown = workspace.review_decision(
        matter.matter_id, matter.owner_id, run.run_id, citation.document_id
    )
    assert shown.citations[0]["excerpt_digest"] == citation.excerpt_digest
    return worker, shown


def test_two_reviewers_confirm_one_revision_and_reject_the_loser_on_reopen(team):
    _, bench, matter, other, citation = team
    workspace = bench.workspace
    workspace.add_member(matter.matter_id, other.owner_id, matter.owner_id)
    run, shown = _review(bench, matter, citation)
    bench._finish_review_run(run)
    barrier = Barrier(2)

    def save(store, actor, decision):
        barrier.wait(timeout=10)
        try:
            return store.adjudicate_review_decision(
                matter.matter_id, actor, run.run_id, shown.document_id, human_decision=decision,
                note=f"Reviewed {decision}", expected_updated_at=shown.updated_at,
            )
        except ReviewDecisionConflict:
            return None

    with closing(WorkspaceStore(workspace.path)) as second, ThreadPoolExecutor(2) as pool:
        first = pool.submit(save, workspace, matter.owner_id, "include")
        rival = pool.submit(save, second, other.owner_id, "exclude")
        results = (first.result(timeout=15), rival.result(timeout=15))
    winner, = (result for result in results if result is not None)
    assert winner.human_note == f"Reviewed {winner.human_decision}"
    assert winner.citations == shown.citations and winner.updated_at != shown.updated_at
    with closing(WorkspaceStore(workspace.path)) as reopened:
        assert reopened.review_decision(
            matter.matter_id, matter.owner_id, run.run_id, shown.document_id
        ) == winner
        with pytest.raises(ReviewDecisionConflict):
            reopened.adjudicate_review_decision(
                matter.matter_id, other.owner_id, run.run_id, shown.document_id,
                human_decision="uncertain", expected_updated_at=shown.updated_at,
            )


def test_recovered_worker_cannot_invalidate_a_human_confirmed_decision(team):
    _, bench, matter, _, citation = team
    workspace = bench.workspace
    old, shown = _review(bench, matter, citation)
    assert workspace.recover_running_review_runs() == 1
    current = workspace.claim_review_run("synthetic-replacement-worker")
    assert current.run_id == old.run_id and current.attempts > old.attempts
    confirmed = workspace.adjudicate_review_decision(
        matter.matter_id, matter.owner_id, old.run_id, shown.document_id,
        human_decision="include", note="Preserve this account.", expected_updated_at=shown.updated_at,
    )
    bench.source_store(matter).remove(shown.document_id)
    with pytest.raises(WorkspaceProblem, match="attempt"):
        bench._record_review_decision(old, shown, ReviewDecisionResult("excluded", "Late result"))
    with pytest.raises(WorkspaceProblem, match="attempt"):
        bench._finish_review_run(old)
    key = (matter.matter_id, matter.owner_id, old.run_id, shown.document_id)
    assert workspace.review_decision(*key) == confirmed
    assert bench._finish_review_run(current).attention_count == 1
    invalidated = workspace.review_decision(*key)
    assert invalidated.machine_decision == "needs_attention" and not invalidated.citations
    assert invalidated.human_note == confirmed.human_note and invalidated.human_decision == "include"
    assert invalidated.reviewed_by == confirmed.reviewed_by and invalidated.updated_at != confirmed.updated_at


def test_revocation_denies_a_previously_authorized_binder_and_cached_citation(team):
    peer, bench, matter, other, citation = team
    workspace = bench.workspace
    workspace.add_member(matter.matter_id, other.owner_id, matter.owner_id)
    base = f"/matters/{matter.slug}"
    drawer = f"{base}/support/{citation.support_token}"
    binder = f"{base}/courtroom-binder"
    assert MARKER in peer.get(drawer, headers=_headers(OTHER)).text
    assert peer.get(drawer + "/page-image", headers=_headers(OTHER)).content.startswith(b"\x89PNG")
    allowed = peer.get(binder, headers=_headers(OTHER))
    assert allowed.status_code == 200
    with zipfile.ZipFile(io.BytesIO(allowed.content)) as archive:
        assert any(MARKER.encode() in archive.read(name) for name in archive.namelist()
                   if name.startswith("originals/"))
    workspace.revoke_member(matter.matter_id, other.owner_id, matter.owner_id)
    for url in (binder, binder + "?scope=cited", drawer, drawer + "/page-image"):
        response = peer.get(url, headers=_headers(OTHER), follow_redirects=False)
        assert response.status_code == 404
        assert MARKER.encode() not in response.content and not response.content.startswith((b"PK", b"\x89PNG"))


def test_foreign_support_tokens_cannot_be_laundered_through_a_second_matter(team):
    peer, bench, matter, other, citation = team
    source = bench.source_store(matter)
    action = source.action_token(source.get(citation.document_id))
    assert bench._current_workflow_citation(other, citation) is None
    for slug in (matter.slug, other.slug):
        base = f"/matters/{slug}"
        for suffix in (
            f"support/{citation.support_token}",
            f"support/{citation.support_token}/page-image",
            f"sources/{action}/page-image",
        ):
            result = peer.get(f"{base}/{suffix}", headers=_headers(OTHER), follow_redirects=False)
            assert result.status_code == 404 and MARKER.encode() not in result.content
        compare = peer.get(f"{base}/compare?left={action}", headers=_headers(OTHER))
        assert compare.status_code == (404 if slug == matter.slug else 200)
        assert MARKER not in compare.text and citation.source_name not in compare.text
        assert citation.source_version_id not in compare.text

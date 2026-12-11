"""The review repository must share the workspace transaction and live authority."""
from contextlib import closing

import pytest

from case_intelligence.workspace_store import WorkspaceProblem, WorkspaceStore
from tests.test_research_and_full_review import ACTOR, _store


@pytest.fixture
def review(tmp_path):
    store, matter = _store(tmp_path, count=2)
    with closing(store):
        principal = store.upsert_principal("test", "review-reader", "Reader", "review-reader")
        actor = principal.principal_id
        store.add_member(matter.matter_id, actor, ACTOR)
        _, version = store.create_review_criterion(
            matter.matter_id, actor, title="Delivery", instructions="Find a receipt."
        )
        run = store.queue_review_run(matter.matter_id, actor, version.criterion_version_id, run_kind="full")
        worker = store.claim_review_run("synthetic-review-worker")
        assert worker.run_id == run.run_id
        pending = store.pending_review_decisions(run.run_id)
        yield store, worker, tuple(item.document_id for item in pending)


def test_revocation_blocks_machine_invalidation_and_new_decisions(review):
    store, worker, (first, second) = review
    store.record_review_decision(worker.run_id, first, decision="included", rationale="Receipt")
    key = worker.matter_id, ACTOR, worker.run_id
    saved = store.review_decisions_for_export(*key)
    with closing(WorkspaceStore(store.path)) as owner:
        owner.revoke_member(worker.matter_id, worker.actor_id, ACTOR)
    with pytest.raises(WorkspaceProblem, match="Access to this matter was removed"):
        store.record_review_decision(worker.run_id, second, decision="excluded", rationale="Late")
    with pytest.raises(WorkspaceProblem, match="Access to this matter was removed"):
        store.mark_review_decision_source_changed(worker.run_id, first)
    assert store.review_decisions_for_export(*key) == saved


def test_restarted_review_rejects_writes_without_the_new_attempt(review):
    store, worker, (first, second) = review
    store.record_review_decision(worker.run_id, first, decision="included", rationale="Receipt")
    assert store.recover_running_review_runs() == 1
    resumed = store.claim_review_run("synthetic-second-worker")
    assert resumed.attempts == worker.attempts + 1
    with pytest.raises(WorkspaceProblem, match="attempt"):
        store.mark_review_decision_source_changed(worker.run_id, first)
    with pytest.raises(WorkspaceProblem, match="attempt"):
        store.record_review_decision(worker.run_id, second, decision="excluded", rationale="Late")
    store.record_review_decision(
        resumed.run_id, second, decision="included", rationale="Receipt", expected_attempt=resumed.attempts
    )
    with pytest.raises(WorkspaceProblem, match="attempt"):
        store.finish_review_run(worker.run_id)
    assert store.fail_review_run(worker.run_id, "Late failure").state == "running"
    assert store.finish_review_run(resumed.run_id, expected_attempt=resumed.attempts).included_count == 2


def test_progress_failure_rolls_back_the_decision_and_the_run(review, monkeypatch):
    store, worker, (first, _) = review
    key = worker.matter_id, ACTOR, worker.run_id
    before = store.review_decisions_for_export(*key)

    def interrupted(*args, **kwargs):
        raise RuntimeError("Synthetic interruption")

    monkeypatch.setattr(store, "_append_review_event_locked", interrupted)
    with pytest.raises(RuntimeError, match="interruption"):
        store.record_review_decision(worker.run_id, first, decision="included", rationale="Receipt")
    with closing(WorkspaceStore(store.path)) as observer:
        assert observer.review_run(*key) == worker
        assert observer.review_decisions_for_export(*key) == before


def test_duplicate_attempt_cannot_replace_human_review(review):
    store, worker, (first, _) = review
    store.record_review_decision(worker.run_id, first, decision="included", rationale="Receipt")
    key = worker.matter_id, ACTOR, worker.run_id, first
    current = store.review_decision(*key)
    accepted = store.adjudicate_review_decision(
        *key, human_decision="include", expected_updated_at=current.updated_at,
        note="Compared against the original.",
    )
    with pytest.raises(WorkspaceProblem, match="human decision"):
        store.record_review_decision(
            worker.run_id, first, decision="excluded", rationale="Late", expected_attempt=worker.attempts,
        )
    assert store.review_decision(*key) == accepted


@pytest.mark.parametrize("ids", [(), ("S1", "S99")])
def test_partial_or_missing_resolution_never_admits_an_inclusion(review, ids):
    from case_intelligence.generation import VerifiedReviewDecision
    from case_intelligence.review_decision_service import review_passages

    store, worker, (first, _) = review
    frozen = store.review_decision(worker.matter_id, ACTOR, worker.run_id, first)
    result = review_passages(
        frozen, authorize=lambda: store.membership(worker.matter_id, worker.actor_id),
        current=lambda: True, cancelled=lambda: False, retrieve=lambda: [frozen],
        classify=lambda _: VerifiedReviewDecision("include", "Proposed inclusion", ids, True, 0),
        resolve=lambda item: item, serialize=lambda item: {"document_id": item.document_id},
    )
    assert result.decision == "needs_attention" and "Proposed inclusion" not in result.rationale
    assert result.citations == [{"document_id": first}]

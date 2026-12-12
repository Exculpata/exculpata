"""Review worker mutations on the caller's locked, immediate workspace transaction."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import json
import sqlite3

from .store_records import WorkspaceProblem


def _same_attempt(run: sqlite3.Row, expected: int | None) -> bool:
    # Older callers have no attempt token. Only a first claim is unambiguous.
    attempt = 1 if expected is None else expected
    return type(attempt) is int and attempt > 0 and run["attempts"] == attempt


class ReviewDecisionRepository:
    """Never owns a connection, a commit, or an independent membership policy."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        membership: Callable[[str, str], object],
        revision_time: Callable[[str], str],
        append_event: Callable[..., None],
    ) -> None:
        self._db = connection
        self._membership = membership
        self._revision_time = revision_time
        self._append_event = append_event

    def _run(self, run_id: str) -> sqlite3.Row:
        if not self._db.in_transaction:
            raise RuntimeError("Review writes require a workspace transaction.")
        row = self._db.execute(
            "SELECT * FROM workbench_review_run WHERE run_id=?", (run_id,)
        ).fetchone()
        if row is None:
            raise KeyError(run_id)
        return row

    def _authorize(self, run: sqlite3.Row) -> None:
        try:
            self._membership(run["matter_id"], run["actor_id"])
        except KeyError as exc:
            raise WorkspaceProblem(
                "Access to this matter was removed during the every-source check."
            ) from exc

    def _worker_item(self, run_id: str, document_id: str, expected_attempt: int | None) -> sqlite3.Row:
        run = self._run(run_id)
        if (
            not _same_attempt(run, expected_attempt)
            or run["state"] != "running"
            or run["cancellation_requested"]
        ):
            raise WorkspaceProblem("This review attempt is no longer active.")
        self._authorize(run)
        item = self._db.execute(
            "SELECT item.matter_id,item.machine_decision,item.human_decision,item.source_version_id,"
            "item.source_basis_digest,item.updated_at,catalog.version_id AS current_version,"
            "catalog.content_basis_digest AS current_basis,catalog.source_state "
            "FROM workbench_review_decision item LEFT JOIN workbench_source_catalog catalog "
            "ON catalog.matter_id=item.matter_id AND catalog.document_id=item.document_id "
            "WHERE item.run_id=? AND item.document_id=? AND item.matter_id=?",
            (run_id, document_id, run["matter_id"]),
        ).fetchone()
        if item is None:
            raise KeyError(document_id)
        return item

    def _event(self, run: sqlite3.Row) -> None:
        self._append_event(
            run["run_id"], state=run["state"], stage=run["stage"], message=run["message"],
            reviewed_count=run["reviewed_count"], snapshot_count=run["snapshot_count"],
            created_at=run["updated_at"],
        )

    def record(
        self, run_id: str, document_id: str, *, expected_attempt: int | None, decision: str,
        rationale: str, citations: Sequence[Mapping[str, object]], error: str,
    ) -> sqlite3.Row:
        frozen = self._worker_item(run_id, document_id, expected_attempt)
        if frozen["human_decision"]:
            raise WorkspaceProblem("This source already has a human decision.")
        if (
            frozen["current_version"] != frozen["source_version_id"]
            or frozen["source_state"] != "ready"
            or not frozen["source_basis_digest"]
            or frozen["current_basis"] != frozen["source_basis_digest"]
            or any(
                citation.get("matter_id") != frozen["matter_id"]
                or citation.get("document_id") != document_id
                or citation.get("source_version_id") != frozen["source_version_id"]
                for citation in citations
            )
        ):
            decision = "needs_attention"
            rationale = "This source changed after the source list was frozen, so its replacement was not reviewed."
            error = "Run a new source check to evaluate the current source version."
            citations = []
        encoded = json.dumps(citations, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 100_000:
            raise ValueError("review citations are too large")
        now = self._revision_time(frozen["updated_at"])
        changed = self._db.execute(
            "UPDATE workbench_review_decision SET machine_decision=?,rationale=?,citations_json=?,"
            "error_message=?,updated_at=? WHERE run_id=? AND document_id=? "
            "AND machine_decision='pending' AND human_decision=''",
            (decision, rationale, encoded, error, now, run_id, document_id),
        ).rowcount
        if not changed:
            return self._run(run_id)
        changed_run = self._db.execute(
            "UPDATE workbench_review_run SET reviewed_count=reviewed_count+1,"
            "included_count=included_count+?,excluded_count=excluded_count+?,"
            "attention_count=attention_count+?,updated_at=? WHERE run_id=? AND state='running'",
            (decision == "included", decision == "excluded", decision == "needs_attention", now, run_id),
        ).rowcount
        if changed_run != 1:
            raise WorkspaceProblem("This review run is no longer active.")
        run = self._run(run_id)
        reviewed, total = run["reviewed_count"], run["snapshot_count"]
        message = f"Reviewed {reviewed:,} of {total:,} frozen sources."
        self._db.execute("UPDATE workbench_review_run SET message=? WHERE run_id=?", (message, run_id))
        updated = self._run(run_id)
        if reviewed in {1, total} or reviewed % 25 == 0:
            self._event(updated)
        return updated

    def invalidate(self, run_id: str, document_id: str, expected_attempt: int) -> sqlite3.Row:
        frozen = self._worker_item(run_id, document_id, expected_attempt)
        prior = frozen["machine_decision"]
        if prior == "pending":
            raise WorkspaceProblem("This source check is not ready to be finalized.")
        now = self._revision_time(frozen["updated_at"])
        changed = self._db.execute(
            "UPDATE workbench_review_decision SET machine_decision='needs_attention',"
            "rationale=?,citations_json='[]',error_message=?,updated_at=? "
            "WHERE run_id=? AND document_id=? AND machine_decision=?",
            (
                "This source changed after the frozen decision was prepared, so its replacement was not reviewed.",
                "Run a new source check to evaluate the current source version.",
                now, run_id, document_id, prior,
            ),
        ).rowcount
        if changed != 1:
            raise WorkspaceProblem("This source decision changed unexpectedly.")
        if prior != "needs_attention":
            self._db.execute(
                "UPDATE workbench_review_run SET included_count=included_count-?,"
                "excluded_count=excluded_count-?,attention_count=attention_count+1,"
                "updated_at=? WHERE run_id=? AND state='running'",
                (prior == "included", prior == "excluded", now, run_id),
            )
        return self._run(run_id)

    def finish(
        self, run_id: str, *, expected_attempt: int | None, now: str, failure: str | None = None
    ) -> sqlite3.Row:
        run = self._run(run_id)
        if not _same_attempt(run, expected_attempt):
            if failure is not None:
                return run
            raise WorkspaceProblem("This review attempt is no longer active.")
        if run["state"] != "running":
            if failure is not None or run["state"] == "succeeded":
                return run
            raise WorkspaceProblem("This review run is no longer active.")
        if failure is None and self._db.execute(
            "SELECT 1 FROM workbench_review_decision WHERE run_id=? "
            "AND machine_decision='pending' LIMIT 1", (run_id,),
        ).fetchone():
            raise WorkspaceProblem("The frozen review population is not complete.")
        if run["cancellation_requested"] or failure == "Review cancelled.":
            state = stage = "cancelled"
            message = "Review cancelled."
        elif failure is not None:
            state = stage = "failed"
            message = failure or "Review could not be completed."
        else:
            self._authorize(run)
            state, stage = "succeeded", "complete"
            message = (
                f"Every-source check complete: {run['included_count']:,} included, "
                f"{run['excluded_count']:,} excluded, {run['attention_count']:,} need attention."
            )
        changed = self._db.execute(
            "UPDATE workbench_review_run SET state=?,stage=?,message=?,worker_id=NULL,"
            "finished_at=?,updated_at=? WHERE run_id=? AND state='running' AND attempts=?",
            (state, stage, message, now, now, run_id, run["attempts"]),
        ).rowcount
        if changed != 1:
            raise WorkspaceProblem("This review attempt is no longer active.")
        updated = self._run(run_id)
        self._event(updated)
        if state == "succeeded":
            self._db.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?", (now, run["matter_id"])
            )
        return updated

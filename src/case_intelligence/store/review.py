"""Criterion versions, review snapshots, attempts and human adjudication."""
from __future__ import annotations

import random
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Mapping, Sequence
from ..review_decision_repository import ReviewDecisionRepository
from ..store_records import (
    ReviewCriterionRecord, ReviewCriterionVersionRecord, ReviewDecisionConflict, ReviewDecisionPageRecord,
    ReviewDecisionRecord, ReviewRunRecord, WorkspaceProblem,
)


_REVIEW_CRITERION = re.compile(r"^review-criterion-[0-9a-f]{32}$")

_REVIEW_CRITERION_VERSION = re.compile(r"^review-version-[0-9a-f]{32}$")

_REVIEW_RUN = re.compile(r"^review-run-[0-9a-f]{32}$")


class ReviewStoreMixin:
    def _criterion_select(self) -> str:
        return (
            "SELECT c.*,COUNT(v.criterion_version_id) AS version_count,"
            "COALESCE(MAX(v.version_number),0) AS current_version_number,"
            "COALESCE((SELECT latest.criterion_version_id FROM workbench_review_criterion_version latest "
            "WHERE latest.matter_id=c.matter_id AND latest.criterion_id=c.criterion_id "
            "ORDER BY latest.version_number DESC LIMIT 1),'') AS current_version_id "
            "FROM workbench_review_criterion c LEFT JOIN workbench_review_criterion_version v "
            "ON v.matter_id=c.matter_id AND v.criterion_id=c.criterion_id "
        )

    def create_review_criterion(
        self, matter_id: str, actor_id: str, *, title: str, instructions: str,
        include_guidance: str = "", exclude_guidance: str = "",
    ) -> tuple[ReviewCriterionRecord, ReviewCriterionVersionRecord]:
        actor = self.membership(matter_id, actor_id).principal_id
        heading = self._safe_text(title, label="Criterion title", maximum=160)
        rule = self._safe_text(
            instructions, label="Review instructions", maximum=8_000, multiline=True
        )
        include = self._safe_text(
            include_guidance, label="Include guidance", maximum=4_000,
            required=False, multiline=True,
        )
        exclude = self._safe_text(
            exclude_guidance, label="Exclude guidance", maximum=4_000,
            required=False, multiline=True,
        )
        criterion_id = f"review-criterion-{uuid.uuid4().hex}"
        version_id = f"review-version-{uuid.uuid4().hex}"
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute(
                "INSERT INTO workbench_review_criterion(criterion_id,matter_id,title,created_by,"
                "created_at,updated_by,updated_at) VALUES (?,?,?,?,?,?,?)",
                (criterion_id, matter_id, heading, actor, now, actor, now),
            )
            self.connection.execute(
                "INSERT INTO workbench_review_criterion_version(criterion_version_id,criterion_id,"
                "matter_id,version_number,instructions,include_guidance,exclude_guidance,"
                "created_by,created_at) VALUES (?,?,?,1,?,?,?,?,?)",
                (version_id, criterion_id, matter_id, rule, include, exclude, actor, now),
            )
            self.connection.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?", (now, matter_id)
            )
        return self.review_criterion(matter_id, criterion_id), self.review_criterion_version(
            matter_id, version_id
        )

    def add_review_criterion_version(
        self, matter_id: str, actor_id: str, criterion_id: str, *, title: str,
        instructions: str, include_guidance: str = "", exclude_guidance: str = "",
    ) -> ReviewCriterionVersionRecord:
        actor = self.membership(matter_id, actor_id).principal_id
        if not _REVIEW_CRITERION.fullmatch(criterion_id or ""):
            raise KeyError(criterion_id)
        heading = self._safe_text(title, label="Criterion title", maximum=160)
        rule = self._safe_text(
            instructions, label="Review instructions", maximum=8_000, multiline=True
        )
        include = self._safe_text(
            include_guidance, label="Include guidance", maximum=4_000,
            required=False, multiline=True,
        )
        exclude = self._safe_text(
            exclude_guidance, label="Exclude guidance", maximum=4_000,
            required=False, multiline=True,
        )
        version_id = f"review-version-{uuid.uuid4().hex}"
        now = self._now()
        with self._lock, self.connection:
            current = self.connection.execute(
                "SELECT COALESCE(MAX(version_number),0)+1 FROM workbench_review_criterion_version "
                "WHERE matter_id=? AND criterion_id=?", (matter_id, criterion_id)
            ).fetchone()
            criterion = self.connection.execute(
                "SELECT 1 FROM workbench_review_criterion WHERE matter_id=? AND criterion_id=?",
                (matter_id, criterion_id),
            ).fetchone()
            if criterion is None:
                raise KeyError(criterion_id)
            version_number = int(current[0])
            self.connection.execute(
                "INSERT INTO workbench_review_criterion_version(criterion_version_id,criterion_id,"
                "matter_id,version_number,instructions,include_guidance,exclude_guidance,"
                "created_by,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (version_id, criterion_id, matter_id, version_number, rule, include, exclude, actor, now),
            )
            self.connection.execute(
                "UPDATE workbench_review_criterion SET title=?,updated_by=?,updated_at=? "
                "WHERE matter_id=? AND criterion_id=?",
                (heading, actor, now, matter_id, criterion_id),
            )
        return self.review_criterion_version(matter_id, version_id)

    def review_criteria(self, matter_id: str, actor_id: str) -> tuple[ReviewCriterionRecord, ...]:
        self.membership(matter_id, actor_id)
        with self._lock:
            rows = self._rows(
                self._criterion_select() + "WHERE c.matter_id=? GROUP BY c.criterion_id "
                "ORDER BY c.updated_at DESC,c.criterion_id", (matter_id,)
            )
        return tuple(self._review_criterion(row) for row in rows)

    def review_criterion(self, matter_id: str, criterion_id: str, *, _snapshot: sqlite3.Connection | None = None) -> ReviewCriterionRecord:
        if not _REVIEW_CRITERION.fullmatch(criterion_id or ""):
            raise KeyError(criterion_id)
        with self._lock:
            row = (_snapshot if _snapshot is not None else self.connection).execute(
                self._criterion_select() + "WHERE c.matter_id=? AND c.criterion_id=? "
                "GROUP BY c.criterion_id", (matter_id, criterion_id)
            ).fetchone()
        if row is None:
            raise KeyError(criterion_id)
        return self._review_criterion(row)

    def review_criterion_version(
        self, matter_id: str, criterion_version_id: str, *, _snapshot: sqlite3.Connection | None = None
    ) -> ReviewCriterionVersionRecord:
        if not _REVIEW_CRITERION_VERSION.fullmatch(criterion_version_id or ""):
            raise KeyError(criterion_version_id)
        with self._lock:
            row = (_snapshot if _snapshot is not None else self.connection).execute(
                "SELECT * FROM workbench_review_criterion_version WHERE matter_id=? "
                "AND criterion_version_id=?", (matter_id, criterion_version_id)
            ).fetchone()
        if row is None:
            raise KeyError(criterion_version_id)
        return self._review_criterion_version(row)

    def review_criterion_versions(
        self, matter_id: str, criterion_id: str
    ) -> tuple[ReviewCriterionVersionRecord, ...]:
        self.review_criterion(matter_id, criterion_id)
        with self._lock:
            rows = self._rows(
                "SELECT * FROM workbench_review_criterion_version WHERE matter_id=? "
                "AND criterion_id=? ORDER BY version_number DESC",
                (matter_id, criterion_id),
            )
        return tuple(self._review_criterion_version(row) for row in rows)

    def _append_review_event_locked(
        self, run_id: str, *, state: str, stage: str, message: str,
        reviewed_count: int, snapshot_count: int, created_at: str,
    ) -> None:
        ordinal = int(
            self.connection.execute(
                "SELECT COALESCE(MAX(ordinal),0)+1 FROM workbench_review_event WHERE run_id=?",
                (run_id,),
            ).fetchone()[0]
        )
        self.connection.execute(
            "INSERT INTO workbench_review_event(run_id,ordinal,state,stage,reviewed_count,"
            "snapshot_count,message,created_at) VALUES (?,?,?,?,?,?,?,?)",
            (run_id, ordinal, state, stage, reviewed_count, snapshot_count, message, created_at),
        )

    def queue_review_run(
        self, matter_id: str, actor_id: str, criterion_version_id: str, *,
        run_kind: str, source_set_id: str | None = None, review_mode: str = "selected_passages",
        text_policy=None,
    ) -> ReviewRunRecord:
        actor = self.membership(matter_id, actor_id).principal_id
        if review_mode not in {"selected_passages", "full_text"} or (review_mode == "full_text" and run_kind != "full"):
            raise WorkspaceProblem("Choose selected passages or all extracted text for the full population.")
        if run_kind not in {"sample", "full"}:
            raise WorkspaceProblem("Choose a sample or every-source run.")
        version = self.review_criterion_version(matter_id, criterion_version_id)
        scope_id = (source_set_id or "").strip() or None
        if scope_id is not None and not self.source_set_document_ids(matter_id, scope_id):
            raise WorkspaceProblem("That source set is empty or no longer available.")
        run_id = f"review-run-{uuid.uuid4().hex}"
        now = self._now()
        from ..full_text_review_budget import DEFAULT_TEXT_POLICY, TextReviewPolicy
        policy = text_policy or DEFAULT_TEXT_POLICY
        if not isinstance(policy, TextReviewPolicy):
            raise ValueError("Invalid full-text policy")
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.membership(matter_id, actor)
            scope_clause = (
                " AND EXISTS (SELECT 1 FROM workbench_source_set_item si WHERE "
                "si.matter_id=c.matter_id AND si.document_id=c.document_id AND si.source_set_id=?)"
                if scope_id is not None else ""
            )
            if review_mode == "full_text":
                from ..full_text_review_budget import admit_locked, source_count_locked
                admit_locked(self.connection, matter_id, actor, policy)
                source_count_locked(self.connection, matter_id, policy, scope_clause=scope_clause,
                                    scope_parameters=(scope_id,) if scope_id else ())
            self.connection.execute(
                "INSERT INTO workbench_review_run(run_id,matter_id,actor_id,criterion_id,"
                "criterion_version_id,source_set_id,run_kind,state,stage,message,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,'queued','snapshotting','Freezing the searchable review population.',?,?)",
                (run_id, matter_id, actor, version.criterion_id, criterion_version_id,
                 scope_id, run_kind, now, now),
            )
            scope_clause = (
                " AND EXISTS (SELECT 1 FROM workbench_source_set_item si WHERE "
                "si.matter_id=c.matter_id AND si.document_id=c.document_id AND si.source_set_id=?)"
                if scope_id is not None else ""
            )
            basis_parameters: tuple[object, ...] = (matter_id,)
            if scope_id is not None:
                basis_parameters += (scope_id,)
            missing_basis = self.connection.execute(
                "SELECT 1 FROM workbench_source_catalog c "
                "WHERE c.matter_id=? AND c.source_state='ready' "
                "AND c.content_basis_digest=''" + scope_clause + " LIMIT 1",
                basis_parameters,
            ).fetchone()
            if missing_basis is not None:
                raise WorkspaceProblem(
                    "One or more searchable sources need exact source-content tracking. "
                    "Reopen the matter to refresh its sources, then retry this review."
                )
            parameters: tuple[object, ...] = (run_id, now, now, matter_id)
            if scope_id is not None:
                parameters += (scope_id,)
            limit_clause = " ORDER BY c.document_id LIMIT 50" if run_kind == "sample" else " ORDER BY c.document_id"
            self.connection.execute(
                "INSERT INTO workbench_review_decision(run_id,matter_id,ordinal,document_id,"
                "source_version_id,source_basis_digest,action_token,source_name,source_kind,"
                "validation_sample,created_at,updated_at) "
                "SELECT ?,c.matter_id,ROW_NUMBER() OVER (ORDER BY c.document_id),c.document_id,"
                "c.version_id,c.content_basis_digest,c.action_token,c.display_name,c.kind,?, ?, ? "
                "FROM workbench_source_catalog c "
                "WHERE c.matter_id=? AND c.source_state='ready'" + scope_clause + limit_clause,
                (parameters[0], 1 if run_kind == "sample" else 0, *parameters[1:]),
            )
            if review_mode == "full_text":
                from ..text_review_repository import FullTextReviewLedger
                try:
                    FullTextReviewLedger(self).enable_locked(run_id, policy=policy, scope_clause=scope_clause,
                        scope_parameters=(scope_id,) if scope_id else ())
                except sqlite3.IntegrityError as exc:
                    from ..full_text_review_budget import sql_limit
                    limit = sql_limit(exc)
                    if limit:
                        raise limit from exc
                    raise
            snapshot_count = int(
                self.connection.execute(
                    "SELECT COUNT(*) FROM workbench_review_decision WHERE run_id=?", (run_id,)
                ).fetchone()[0]
            )
            if snapshot_count == 0:
                raise WorkspaceProblem("No searchable source is available for this review.")
            if run_kind == "full":
                sample_size = min(snapshot_count, 50)
                # The run id is a durable, non-content seed: the sample is
                # unpredictable before the run, reproducible afterward, and
                # is not biased toward filename/document-id intervals.
                sample_ordinals = set(
                    random.Random(run_id).sample(
                        range(1, snapshot_count + 1), sample_size
                    )
                )
                self.connection.executemany(
                    "UPDATE workbench_review_decision SET validation_sample=1 WHERE run_id=? AND ordinal=?",
                    [(run_id, ordinal) for ordinal in sorted(sample_ordinals)],
                )
            self.connection.execute(
                "UPDATE workbench_review_run SET snapshot_count=?,message=?,updated_at=? WHERE run_id=?",
                (snapshot_count, f"{snapshot_count:,} searchable source(s) frozen for review.", now, run_id),
            )
            self._append_review_event_locked(
                run_id, state="queued", stage="snapshotting",
                message=f"{snapshot_count:,} searchable source(s) frozen for review.",
                reviewed_count=0, snapshot_count=snapshot_count, created_at=now,
            )
            self.connection.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?", (now, matter_id)
            )
            row = self.connection.execute(
                "SELECT * FROM workbench_review_run WHERE run_id=?", (run_id,)
            ).fetchone()
        return self._review_run(row)

    def review_run(
        self,
        matter_id: str,
        actor_id: str,
        run_id: str,
        *,
        administrator_override: bool = False,
        _snapshot: sqlite3.Connection | None = None,
    ) -> ReviewRunRecord:
        self._authorize_export_read(
            matter_id,
            actor_id,
            administrator_override=administrator_override,
        )
        if not _REVIEW_RUN.fullmatch(run_id or ""):
            raise KeyError(run_id)
        with self._lock:
            row = (_snapshot if _snapshot is not None else self.connection).execute(
                "SELECT * FROM workbench_review_run WHERE matter_id=? AND run_id=?",
                (matter_id, run_id),
            ).fetchone()
        if row is None:
            raise KeyError(run_id)
        return self._review_run(row)

    def review_runs(
        self,
        matter_id: str,
        actor_id: str,
        *,
        limit: int = 100,
        administrator_override: bool = False,
    ) -> tuple[ReviewRunRecord, ...]:
        self._authorize_export_read(
            matter_id,
            actor_id,
            administrator_override=administrator_override,
        )
        bounded = min(max(int(limit), 1), 500)
        with self._lock:
            rows = self._rows(
                "SELECT * FROM workbench_review_run WHERE matter_id=? "
                "ORDER BY created_at DESC,run_id DESC LIMIT ?", (matter_id, bounded)
            )
        return tuple(self._review_run(row) for row in rows)

    def review_runs_for_final_bundle(
        self,
        matter_id: str,
        actor_id: str,
        *,
        maximum: int,
        administrator_override: bool = False,
    ) -> tuple[ReviewRunRecord, ...]:
        """Return at most one over the explicit final-bundle ledger bound."""

        self._authorize_export_read(
            matter_id,
            actor_id,
            administrator_override=administrator_override,
        )
        bounded = int(maximum)
        if bounded < 1 or bounded > 500:
            raise ValueError("final-bundle every-source-check bound is invalid")
        with self._lock:
            rows = self._rows(
                "SELECT * FROM workbench_review_run WHERE matter_id=? "
                "ORDER BY created_at DESC,run_id DESC LIMIT ?",
                (matter_id, bounded + 1),
            )
        return tuple(self._review_run(row) for row in rows)

    def review_runs_for_actor(
        self, actor_id: str, *, limit: int = 150
    ) -> tuple[ReviewRunRecord, ...]:
        """Return recent shared full-review work across active memberships."""

        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        bounded = min(max(int(limit), 1), 500)
        with self._lock:
            rows = self._rows(
                "SELECT j.* FROM workbench_review_run j "
                "JOIN workbench_effective_membership mm ON mm.matter_id=j.matter_id "
                "AND mm.principal_id=? AND mm.state='active' "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=j.matter_id "
                "AND ml.state='active' "
                "ORDER BY j.updated_at DESC,j.run_id DESC LIMIT ?",
                (actor, bounded),
            )
        return tuple(self._review_run(row) for row in rows)

    def recover_running_review_runs(self) -> int:
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            rows = self._rows(
                "SELECT run_id,cancellation_requested,reviewed_count,snapshot_count "
                "FROM workbench_review_run WHERE state='running' AND matter_id IN (SELECT matter_id FROM workbench_matter_lifecycle WHERE state='active') ORDER BY created_at,run_id"
            )
            for row in rows:
                cancelled = bool(row["cancellation_requested"])
                state = "cancelled" if cancelled else "queued"
                stage = "cancelled" if cancelled else "reviewing"
                message = (
                    "Cancelled during restart recovery." if cancelled
                    else "Queued again after restart. Saved source decisions will be resumed."
                )
                if not cancelled:
                    from ..full_text_review_budget import charge_control_locked, TextReviewLimit
                    try:
                        charge_control_locked(self.connection, row["run_id"])
                    except TextReviewLimit as exc:
                        state = stage = "failed"
                        message = str(exc)
                        self.connection.execute("UPDATE workbench_text_review_budget SET limit_reason=? WHERE run_id=?", (message,row["run_id"]))
                self.connection.execute(
                    "UPDATE workbench_review_run SET state=?,stage=?,message=?,worker_id=NULL,"
                    "started_at=NULL,finished_at=?,updated_at=? WHERE run_id=? AND state='running'",
                    (state, stage, message, now if state in {"cancelled", "failed"} else None, now, row["run_id"]),
                )
                self._append_review_event_locked(
                    row["run_id"], state=state, stage=stage, message=message,
                    reviewed_count=int(row["reviewed_count"]), snapshot_count=int(row["snapshot_count"]),
                    created_at=now,
                )
        return len(rows)

    def claim_review_run(self, worker_id: str) -> ReviewRunRecord | None:
        worker = self._safe_text(worker_id, label="Worker identity", maximum=100)
        now = self._now()
        lane_last_claim = (
            "(SELECT MAX(h.last_claimed_at) FROM workbench_review_run h "
            "WHERE h.actor_id=q.actor_id AND h.matter_id=q.matter_id)"
        )
        with self._lock, self.connection:
            selected = self.connection.execute(
                "SELECT q.run_id FROM workbench_review_run q JOIN workbench_matter_lifecycle ml "
                "ON ml.matter_id=q.matter_id WHERE q.state='queued' AND ml.state='active' "
                f"ORDER BY CASE WHEN {lane_last_claim} IS NULL THEN 0 ELSE 1 END,"
                f"{lane_last_claim},q.created_at,q.run_id LIMIT 1"
            ).fetchone()
            if selected is None:
                return None
            changed = self.connection.execute(
                "UPDATE workbench_review_run SET state='running',stage='reviewing',"
                "attempts=attempts+1,worker_id=?,cancellation_requested=0,"
                "message='Reviewing the frozen source population.',started_at=COALESCE(started_at,?),"
                "last_claimed_at=?,finished_at=NULL,updated_at=? WHERE run_id=? AND state='queued'",
                (worker, now, now, now, selected["run_id"]),
            ).rowcount
            if changed != 1:
                return None
            row = self.connection.execute(
                "SELECT * FROM workbench_review_run WHERE run_id=?", (selected["run_id"],)
            ).fetchone()
            self._append_review_event_locked(
                selected["run_id"], state="running", stage="reviewing",
                message="Reviewing the frozen source population.",
                reviewed_count=int(row["reviewed_count"]), snapshot_count=int(row["snapshot_count"]),
                created_at=now,
            )
        return self._review_run(row)

    def next_review_decision(self, run_id: str) -> ReviewDecisionRecord | None:
        pending = self.pending_review_decisions(run_id, limit=1)
        return pending[0] if pending else None

    def pending_review_decisions(
        self, run_id: str, *, limit: int = 2
    ) -> tuple[ReviewDecisionRecord, ...]:
        if not _REVIEW_RUN.fullmatch(run_id or ""):
            raise KeyError(run_id)
        bounded_limit = min(max(int(limit), 1), 8)
        with self._lock:
            rows = self._rows(
                "SELECT * FROM workbench_review_decision WHERE run_id=? AND machine_decision='pending' "
                "ORDER BY ordinal LIMIT ?", (run_id, bounded_limit)
            )
        return tuple(self._review_decision(row) for row in rows)

    def review_cancellation_requested(self, run_id: str) -> bool:
        with self._lock:
            row = self.connection.execute(
                "SELECT cancellation_requested,state FROM workbench_review_run WHERE run_id=?", (run_id,)
            ).fetchone()
        if row is None:
            raise KeyError(run_id)
        return bool(row["cancellation_requested"] or row["state"] == "cancelled")

    @contextmanager
    def _review_writes(self):
        """Fence each worker mutation before reading its attempt or authorization."""
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            yield ReviewDecisionRepository(
                self.connection, membership=self.membership, revision_time=self._next_edit_time,
                append_event=self._append_review_event_locked,
            )

    def record_review_decision(
        self, run_id: str, document_id: str, *, decision: str, rationale: str,
        citations: Sequence[Mapping[str, object]] = (), error_message: str = "",
        expected_attempt: int | None = None,
    ) -> ReviewRunRecord:
        if decision not in {"included", "excluded", "needs_attention"}:
            raise ValueError("invalid review decision")
        reason = self._derived_text(
            rationale, label="Decision rationale", maximum=4_000, required=False, multiline=True
        )
        error = self._safe_text(
            error_message, label="Decision error", maximum=500, required=False, multiline=True
        )
        prepared_citations = [dict(item) for item in citations]
        if len(prepared_citations) > 12:
            raise ValueError("review citations are too large")
        with self._review_writes() as repository:
            return self._review_run(repository.record(
                run_id, document_id, expected_attempt=expected_attempt, decision=decision,
                rationale=reason, citations=prepared_citations, error=error,
            ))

    def finish_review_run(self, run_id: str, *, expected_attempt: int | None = None) -> ReviewRunRecord:
        with self._review_writes() as repository:
            return self._review_run(repository.finish(run_id, expected_attempt=expected_attempt, now=self._now()))

    def mark_review_decision_source_changed(
        self, run_id: str, document_id: str, *, expected_attempt: int = 1
    ) -> ReviewRunRecord:
        """Invalidate machine support without replacing the recorded human decision."""
        with self._review_writes() as repository:
            return self._review_run(repository.invalidate(run_id, document_id, expected_attempt))

    def fail_review_run(self, run_id: str, message: str, *, expected_attempt: int | None = None) -> ReviewRunRecord:
        value = self._safe_text(message, label="Review status", maximum=240, required=False)
        with self._review_writes() as repository:
            return self._review_run(repository.finish(
                run_id, expected_attempt=expected_attempt, now=self._now(), failure=value,
            ))

    def cancel_review_run(self, matter_id: str, actor_id: str, run_id: str) -> ReviewRunRecord:
        run = self.review_run(matter_id, actor_id, run_id)
        if run.actor_id != actor_id:
            raise WorkspaceProblem("Only the reviewer who started this run can cancel it.")
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            run = self.review_run(matter_id, actor_id, run_id)
            if run.state == "running" and run.cancellation_requested:
                return run
            if run.state == "queued":
                state, stage, message, finished = "cancelled", "cancelled", "Review cancelled before it started.", now
            elif run.state == "running":
                state, stage, message, finished = "running", "cancelling", "Cancelling after the current source.", None
            elif run.state == "cancelled":
                return run
            else:
                raise WorkspaceProblem("This review run can no longer be cancelled.")
            self.connection.execute(
                "UPDATE workbench_review_run SET state=?,stage=?,message=?,cancellation_requested=1,"
                "finished_at=?,updated_at=? WHERE run_id=?",
                (state, stage, message, finished, now, run_id),
            )
            self._append_review_event_locked(
                run_id, state=state, stage=stage, message=message,
                reviewed_count=run.reviewed_count, snapshot_count=run.snapshot_count, created_at=now,
            )
            row = self.connection.execute(
                "SELECT * FROM workbench_review_run WHERE run_id=?", (run_id,)
            ).fetchone()
        return self._review_run(row)

    def retry_review_run(self, matter_id: str, actor_id: str, run_id: str) -> ReviewRunRecord:
        run = self.review_run(matter_id, actor_id, run_id)
        if run.actor_id != actor_id:
            raise WorkspaceProblem("Only the reviewer who started this run can retry it.")
        if run.state in {"queued", "running"}:
            return run
        if run.state not in {"failed", "cancelled"}:
            raise WorkspaceProblem("This completed review does not need to be retried.")
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.membership(matter_id, actor_id)
            run = self.review_run(matter_id, actor_id, run_id)
            if run.state in {"queued", "running"}:
                return run
            if run.state not in {"failed", "cancelled"}:
                raise WorkspaceProblem("This completed review does not need to be retried.")
            from ..full_text_review_budget import policy_for, reacquire_locked
            if self.connection.execute("SELECT 1 FROM workbench_text_review WHERE run_id=?", (run_id,)).fetchone():
                reacquire_locked(self.connection, run, policy_for(self.connection, run_id))
            self.connection.execute(
                "UPDATE workbench_review_run SET state='queued',stage='reviewing',"
                "message='Review queued to resume saved decisions.',worker_id=NULL,"
                "cancellation_requested=0,started_at=NULL,finished_at=NULL,updated_at=? WHERE run_id=?",
                (now, run_id),
            )
            self._append_review_event_locked(
                run_id, state="queued", stage="reviewing",
                message="Review queued to resume saved decisions.",
                reviewed_count=run.reviewed_count, snapshot_count=run.snapshot_count, created_at=now,
            )
            row = self.connection.execute(
                "SELECT * FROM workbench_review_run WHERE run_id=?", (run_id,)
            ).fetchone()
        return self._review_run(row)

    def review_decisions(
        self, matter_id: str, actor_id: str, run_id: str, *, page: int = 1,
        page_size: int = 50, decision_filter: str = "", validation_only: bool = False,
    ) -> ReviewDecisionPageRecord:
        self.review_run(matter_id, actor_id, run_id)
        state = (decision_filter or "").strip()
        if state not in {"", "pending", "included", "excluded", "needs_attention"}:
            raise WorkspaceProblem("Choose a valid review decision filter.")
        page_size_value = min(max(int(page_size), 10), 100)
        clauses = ["run_id=?"]
        parameters: list[object] = [run_id]
        if state:
            clauses.append("machine_decision=?")
            parameters.append(state)
        if validation_only:
            clauses.append("validation_sample=1")
        where = " AND ".join(clauses)
        with self._lock:
            total = int(
                self.connection.execute(
                    "SELECT COUNT(*) FROM workbench_review_decision WHERE " + where,
                    parameters,
                ).fetchone()[0]
            )
            total_pages = max((total + page_size_value - 1) // page_size_value, 1)
            page_value = min(max(int(page), 1), total_pages)
            rows = self._rows(
                "SELECT * FROM workbench_review_decision WHERE " + where
                + " ORDER BY ordinal LIMIT ? OFFSET ?",
                (*parameters, page_size_value, (page_value - 1) * page_size_value),
            )
            count_rows = self._rows(
                "SELECT machine_decision,COUNT(*) AS count FROM workbench_review_decision "
                "WHERE run_id=? GROUP BY machine_decision", (run_id,)
            )
        counts = {key: 0 for key in ("pending", "included", "excluded", "needs_attention")}
        counts.update({row["machine_decision"]: int(row["count"]) for row in count_rows})
        counts["all"] = sum(counts.values())
        return ReviewDecisionPageRecord(
            tuple(self._review_decision(row) for row in rows), page_value, page_size_value,
            total, total_pages, counts, state, bool(validation_only),
        )

    def review_decision(
        self, matter_id: str, actor_id: str, run_id: str, document_id: str
    ) -> ReviewDecisionRecord:
        self.review_run(matter_id, actor_id, run_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM workbench_review_decision WHERE run_id=? AND document_id=?",
                (run_id, self._source_document_id(document_id)),
            ).fetchone()
        if row is None:
            raise KeyError(document_id)
        return self._review_decision(row)

    def review_decisions_for_export(
        self,
        matter_id: str,
        actor_id: str,
        run_id: str,
        *,
        limit: int = 100_000,
        after_ordinal: int = 0,
        administrator_override: bool = False,
        _snapshot: sqlite3.Connection | None = None,
    ) -> tuple[ReviewDecisionRecord, ...]:
        self._authorize_export_read(
            matter_id,
            actor_id,
            administrator_override=administrator_override,
        )
        if not _REVIEW_RUN.fullmatch(run_id or ""):
            raise KeyError(run_id)
        bounded = min(max(int(limit), 1), 100_000)
        cursor = max(int(after_ordinal), 0)
        with self._lock:
            run = (_snapshot if _snapshot is not None else self.connection).execute(
                "SELECT 1 FROM workbench_review_run WHERE matter_id=? AND run_id=?",
                (matter_id, run_id),
            ).fetchone()
            if run is None:
                raise KeyError(run_id)
            rows = self._rows(
                "SELECT * FROM workbench_review_decision WHERE run_id=? AND ordinal>? "
                "ORDER BY ordinal LIMIT ?", (run_id, cursor, bounded),
                _snapshot=_snapshot,
            )
        return tuple(self._review_decision(row) for row in rows)

    def _next_edit_time(self, previous: str, *, advance: bool = True) -> str:
        earlier = datetime.fromisoformat(previous.replace("Z", "+00:00"))
        return self._timestamp(max(self.current_time(), earlier + timedelta(microseconds=int(advance))))

    def adjudicate_review_decision(
        self, matter_id: str, actor_id: str, run_id: str, document_id: str, *,
        human_decision: str, expected_updated_at: str, note: str = "",
    ) -> ReviewDecisionRecord:
        if human_decision not in {"agree", "include", "exclude", "uncertain"}:
            raise WorkspaceProblem("Choose agree, include, exclude, or uncertain.")
        comment = self._safe_text(
            note, label="Validation note", maximum=2_000, required=False, multiline=True
        )
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            actor = self.membership(matter_id, actor_id).principal_id
            current = self.review_decision(matter_id, actor, run_id, document_id)
            if not expected_updated_at or expected_updated_at != current.updated_at:
                raise ReviewDecisionConflict(
                    "This source review changed since the page was opened. Compare the saved review before trying again."
                )
            if current.machine_decision == "pending":
                raise WorkspaceProblem("This source decision is still pending. Wait for it to finish before reviewing it.")
            now = self._next_edit_time(current.updated_at)
            self.connection.execute(
                "UPDATE workbench_review_decision SET human_decision=?,human_note=?,reviewed_by=?,"
                "reviewed_at=?,updated_at=? WHERE run_id=? AND matter_id=? AND document_id=?",
                (human_decision, comment, actor, now, now, run_id, matter_id, current.document_id),
            )
            return self.review_decision(matter_id, actor, run_id, current.document_id)

    def review_validation_metrics(
        self,
        matter_id: str,
        actor_id: str,
        run_id: str,
        *,
        administrator_override: bool = False,
        _snapshot: sqlite3.Connection | None = None,
    ) -> Mapping[str, object]:
        self._authorize_export_read(
            matter_id,
            actor_id,
            administrator_override=administrator_override,
        )
        if not _REVIEW_RUN.fullmatch(run_id or ""):
            raise KeyError(run_id)
        with self._lock:
            run = (_snapshot if _snapshot is not None else self.connection).execute(
                "SELECT 1 FROM workbench_review_run WHERE matter_id=? AND run_id=?",
                (matter_id, run_id),
            ).fetchone()
            if run is None:
                raise KeyError(run_id)
            rows = self._rows(
                "SELECT machine_decision,human_decision FROM workbench_review_decision "
                "WHERE run_id=? AND validation_sample=1 AND human_decision<>''",
                (run_id,),
                _snapshot=_snapshot,
            )
            sample_total = int(
                (_snapshot if _snapshot is not None else self.connection).execute(
                    "SELECT COUNT(*) FROM workbench_review_decision WHERE run_id=? "
                    "AND validation_sample=1", (run_id,)
                ).fetchone()[0]
            )
        tp = fp = fn = tn = uncertain = unscored = 0
        for row in rows:
            human = row["human_decision"]
            machine = row["machine_decision"]
            if human == "uncertain":
                uncertain += 1
                continue
            if machine not in {"included", "excluded"}:
                unscored += 1
                continue
            actual = machine if human == "agree" else ("included" if human == "include" else "excluded")
            if machine == "included" and actual == "included": tp += 1
            elif machine == "included" and actual == "excluded": fp += 1
            elif machine == "excluded" and actual == "included": fn += 1
            else: tn += 1
        adjudicated = tp + fp + fn + tn
        ratio = lambda numerator, denominator: (numerator / denominator) if denominator else None
        return {
            "sample_total": sample_total,
            "reviewed_total": len(rows),
            "adjudicated_total": adjudicated,
            "uncertain_total": uncertain,
            "unscored_total": unscored,
            "true_positive": tp,
            "false_positive": fp,
            "false_negative": fn,
            "true_negative": tn,
            "precision": ratio(tp, tp + fp),
            "recall": ratio(tp, tp + fn),
            "elusion": ratio(fn, fn + tn),
            "richness": ratio(tp + fn, adjudicated),
            "error_rate": ratio(fp + fn, adjudicated),
        }

    def review_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._rows(
                "SELECT state,COUNT(*) AS count FROM workbench_review_run GROUP BY state"
            )
        counts = {state: 0 for state in ("queued", "running", "succeeded", "failed", "cancelled")}
        counts.update({row["state"]: int(row["count"]) for row in rows})
        return counts

"""Admit, inspect and claim durable research jobs under the workspace lock."""
from __future__ import annotations

import json
import re
import uuid
from typing import Callable, Mapping
from ..store_records import ResearchEventRecord, ResearchJobRecord, WorkspaceProblem, is_full_text_synthesis


_RESEARCH_JOB = re.compile(r"^research-job-[0-9a-f]{32}$")

_RESEARCH_REQUEST = re.compile(r"^research-request-[0-9a-f]{32}$")


class ResearchStoreMixin:
    def _append_research_event_locked(
        self,
        job_id: str,
        *,
        state: str,
        stage: str,
        message: str,
        completed_steps: int,
        total_steps: int,
        created_at: str,
    ) -> None:
        ordinal = int(
            self.connection.execute(
                "SELECT COALESCE(MAX(ordinal),0)+1 FROM workbench_research_event WHERE job_id=?",
                (job_id,),
            ).fetchone()[0]
        )
        self.connection.execute(
            "INSERT INTO workbench_research_event(job_id,ordinal,state,stage,"
            "completed_steps,total_steps,message,created_at) VALUES (?,?,?,?,?,?,?,?)",
            (job_id, ordinal, state, stage, completed_steps, total_steps, message, created_at),
        )

    def queue_research_job(
        self,
        matter_id: str,
        actor_id: str,
        question: str,
        title: str,
        idempotency_key: str,
        source_set_id: str | None = None,
        *,
        conversation_id: str | None = None,
        initial_plan: Mapping[str, object] | None = None,
        initial_result: Mapping[str, object] | None = None,
        validate_locked: Callable[[], None] | None = None,
    ) -> tuple[ResearchJobRecord, bool]:
        actor = self.membership(matter_id, actor_id).principal_id
        value = self._safe_text(question, label="Research question", maximum=2_000,
            multiline=is_full_text_synthesis(initial_plan, initial_result))
        heading = self._safe_text(title, label="Research title", maximum=160)
        if not _RESEARCH_REQUEST.fullmatch(idempotency_key or ""):
            raise WorkspaceProblem("The research request expired. Refresh and try again.")
        scope_id = (source_set_id or "").strip() or None
        conversation_ref = (conversation_id or "").strip() or None
        if scope_id is not None:
            if not self.source_set_document_ids(matter_id, scope_id):
                raise WorkspaceProblem("That source set is empty or no longer available.")
        now = self._now()
        plan_json = json.dumps(dict(initial_plan or {}), ensure_ascii=False, separators=(",", ":"))
        result_json = json.dumps(dict(initial_result or {}), ensure_ascii=False, separators=(",", ":"))
        if len(plan_json) > 40_000 or len(result_json) > 2_000_000:
            raise WorkspaceProblem("This synthesis input exceeds the saved-work limit.")
        if is_full_text_synthesis(initial_plan, initial_result) and validate_locked is None:
            raise WorkspaceProblem("Full-text synthesis admission requires its frozen-input validator.")
        with self._lock, self.connection:
            # Admission across the answer and research tables must share the
            # same database write lock, including across process-local stores.
            self.connection.execute("BEGIN IMMEDIATE")
            self.membership(matter_id, actor)
            if validate_locked is not None:
                validate_locked()
            existing = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE actor_id=? AND matter_id=? "
                "AND idempotency_key=?",
                (actor, matter_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                if (
                    existing["question"] != value
                    or existing["title"] != heading
                    or existing["source_set_id"] != scope_id
                    or existing["conversation_id"] != conversation_ref
                    or (initial_plan is not None and json.loads(existing["plan_json"]) != dict(initial_plan))
                ):
                    raise WorkspaceProblem(
                        "That saved request belongs to different investigation details. Refresh and try again."
                    )
                return self._research_job(existing), False
            job_id = f"research-job-{uuid.uuid4().hex}"
            if conversation_ref is not None:
                bound = self.connection.execute(
                    "SELECT c.title,c.updated_at,(SELECT COUNT(*) FROM workbench_message existing "
                    "WHERE existing.conversation_id=c.conversation_id) AS message_count "
                    "FROM workbench_conversation c "
                    "JOIN workbench_conversation_organization organization "
                    "ON organization.conversation_id=c.conversation_id "
                    "JOIN workbench_effective_membership mm ON mm.matter_id=c.matter_id "
                    "JOIN workbench_principal p ON p.principal_id=mm.principal_id "
                    "JOIN workbench_matter_lifecycle ml ON ml.matter_id=c.matter_id "
                    "WHERE c.conversation_id=? AND c.matter_id=? AND mm.principal_id=? "
                    "AND mm.state='active' AND p.active=1 AND ml.state='active' "
                    "AND organization.state='active'",
                    (conversation_ref, matter_id, actor),
                ).fetchone()
                if bound is None:
                    raise WorkspaceProblem(
                        "That conversation is not available in this matter."
                    )
                active_answer = self.connection.execute(
                    "SELECT 1 FROM workbench_answer_job WHERE conversation_id=? "
                    "AND matter_id=? AND state IN ('queued','running') LIMIT 1",
                    (conversation_ref, matter_id),
                ).fetchone()
                active_research = self.connection.execute(
                    "SELECT 1 FROM workbench_research_job WHERE conversation_id=? "
                    "AND matter_id=? AND state IN ('queued','running') LIMIT 1",
                    (conversation_ref, matter_id),
                ).fetchone()
                if active_answer is not None or active_research is not None:
                    raise WorkspaceProblem(
                        "This conversation already has review work in progress."
                    )
                if int(bound["message_count"]) == 0 and bound["title"] in {
                    "Case review",
                    "New conversation",
                }:
                    self.connection.execute(
                        "UPDATE workbench_conversation SET title=?,updated_at=? "
                        "WHERE conversation_id=? AND matter_id=?",
                        (
                            self._automatic_conversation_title(value), self._next_edit_time(bound["updated_at"]),
                            conversation_ref,
                            matter_id,
                        ),
                    )
                question_message_id = f"message-{uuid.uuid4().hex}"
                ordinal = int(
                    self.connection.execute(
                        "SELECT COALESCE(MAX(ordinal),0)+1 FROM workbench_message "
                        "WHERE conversation_id=?",
                        (conversation_ref,),
                    ).fetchone()[0]
                )
                request_payload = json.dumps(
                    {
                        "kind": "research-request",
                        "workflow": "research",
                        "research_job_id": job_id,
                    },
                    separators=(",", ":"),
                )
                self.connection.execute(
                    "INSERT INTO workbench_message(message_id,conversation_id,ordinal,role,"
                    "content,payload_json,created_at) VALUES (?,?,?,'user',?,?,?)",
                    (
                        question_message_id,
                        conversation_ref,
                        ordinal,
                        value,
                        request_payload,
                        now,
                    ),
                )
            self.connection.execute(
                "INSERT INTO workbench_research_job(job_id,matter_id,actor_id,idempotency_key,"
                "question,title,source_set_id,conversation_id,state,stage,message,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,'queued','queued','Research saved and queued.',?,?)",
                (
                    job_id,
                    matter_id,
                    actor,
                    idempotency_key,
                    value,
                    heading,
                    scope_id,
                    conversation_ref,
                    now,
                    now,
                ),
            )
            if initial_plan is not None or initial_result is not None:
                self.connection.execute(
                    "UPDATE workbench_research_job SET plan_json=?,result_json=?,total_steps=2 WHERE job_id=?",
                    (plan_json, result_json, job_id),
                )
                if is_full_text_synthesis(initial_plan, initial_result):
                    from ..synthesis_input import validate_job_input
                    initial_row = self.connection.execute(
                        "SELECT * FROM workbench_research_job WHERE job_id=?", (job_id,),
                    ).fetchone()
                    validate_job_input(self._research_job(initial_row))
                    self.connection.execute(
                        "UPDATE workbench_research_job SET candidate_count=?,evidence_count=?,message=? WHERE job_id=?",
                        (initial_result["full_text_synthesis_input"]["counts"]["candidate_findings"],
                         len(initial_result["evidence"]), "Saved full-text findings queued for synthesis.", job_id),
                    )
            self._append_research_event_locked(
                job_id, state="queued", stage="queued", message="Research saved and queued.",
                completed_steps=0, total_steps=0, created_at=now,
            )
            self.connection.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?", (now, matter_id)
            )
            if conversation_ref is not None:
                self._touch_conversation_locked(matter_id, conversation_ref)
            row = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE job_id=?", (job_id,)
            ).fetchone()
        return self._research_job(row), True

    def research_job(
        self,
        matter_id: str,
        actor_id: str,
        job_id: str,
        *,
        administrator_override: bool = False,
    ) -> ResearchJobRecord:
        self._authorize_export_read(
            matter_id,
            actor_id,
            administrator_override=administrator_override,
        )
        if not _RESEARCH_JOB.fullmatch(job_id or ""):
            raise KeyError(job_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE matter_id=? AND job_id=?",
                (matter_id, job_id),
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        return self._research_job(row)

    def research_jobs(
        self,
        matter_id: str,
        actor_id: str,
        *,
        limit: int = 100,
        administrator_override: bool = False,
    ) -> tuple[ResearchJobRecord, ...]:
        self._authorize_export_read(
            matter_id,
            actor_id,
            administrator_override=administrator_override,
        )
        bounded = min(max(int(limit), 1), 500)
        with self._lock:
            rows = self._rows(
                "SELECT * FROM workbench_research_job WHERE matter_id=? "
                "ORDER BY created_at DESC,job_id DESC LIMIT ?", (matter_id, bounded)
            )
        return tuple(self._research_job(row) for row in rows)

    def succeeded_research_jobs_for_final_bundle(
        self,
        matter_id: str,
        actor_id: str,
        *,
        maximum: int,
        administrator_override: bool = False,
    ) -> tuple[ResearchJobRecord, ...]:
        """Return at most one over the explicit final-bundle ledger bound."""

        self._authorize_export_read(
            matter_id,
            actor_id,
            administrator_override=administrator_override,
        )
        bounded = int(maximum)
        if bounded < 1 or bounded > 500:
            raise ValueError("final-bundle investigation bound is invalid")
        with self._lock:
            rows = self._rows(
                "SELECT * FROM workbench_research_job WHERE matter_id=? "
                "AND state='succeeded' ORDER BY created_at DESC,job_id DESC LIMIT ?",
                (matter_id, bounded + 1),
            )
        return tuple(self._research_job(row) for row in rows)

    def research_jobs_for_actor(
        self, actor_id: str, *, limit: int = 150
    ) -> tuple[ResearchJobRecord, ...]:
        """Return recent shared research work across active memberships."""

        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        bounded = min(max(int(limit), 1), 500)
        with self._lock:
            rows = self._rows(
                "SELECT j.* FROM workbench_research_job j "
                "JOIN workbench_effective_membership mm ON mm.matter_id=j.matter_id "
                "AND mm.principal_id=? AND mm.state='active' "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=j.matter_id "
                "AND ml.state='active' "
                "ORDER BY j.updated_at DESC,j.job_id DESC LIMIT ?",
                (actor, bounded),
            )
        return tuple(self._research_job(row) for row in rows)

    def research_events(self, matter_id: str, actor_id: str, job_id: str) -> tuple[ResearchEventRecord, ...]:
        self.research_job(matter_id, actor_id, job_id)
        with self._lock:
            rows = self._rows(
                "SELECT * FROM workbench_research_event WHERE job_id=? ORDER BY ordinal", (job_id,)
            )
        return tuple(self._research_event(row) for row in rows)

    def recover_running_research_jobs(self) -> int:
        now = self._now()
        with self._lock, self.connection:
            # Recovery may overlap a delayed worker on another connection.
            # Freeze its latest charged checkpoint before reading and requeueing.
            self.connection.execute("BEGIN IMMEDIATE")
            rows = self._rows(
                "SELECT job_id,cancellation_requested,total_steps,completed_steps,result_json "
                "FROM workbench_research_job WHERE state='running' AND matter_id IN (SELECT matter_id FROM workbench_matter_lifecycle WHERE state='active') ORDER BY created_at,job_id"
            )
            for row in rows:
                cancelled = bool(row["cancellation_requested"])
                state = "cancelled" if cancelled else "queued"
                stage = "cancelled" if cancelled else "queued"
                message = (
                    "Cancelled during restart recovery." if cancelled
                    else "Queued again after the workbench restarted. Completed evidence is preserved."
                )
                result = json.loads(row["result_json"] or "{}")
                if cancelled:
                    result["stop_reason"] = "cancelled"
                encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
                self.connection.execute(
                    "UPDATE workbench_research_job SET result_json=?,state=?,stage=?,message=?,worker_id=NULL,"
                    "started_at=NULL,finished_at=?,updated_at=? WHERE job_id=? AND state='running'",
                    (encoded, state, stage, message, now if cancelled else None, now, row["job_id"]),
                )
                self._append_research_event_locked(
                    row["job_id"], state=state, stage=stage, message=message,
                    completed_steps=int(row["completed_steps"]), total_steps=int(row["total_steps"]),
                    created_at=now,
                )
        return len(rows)

    def claim_research_job(self, worker_id: str) -> ResearchJobRecord | None:
        worker = self._safe_text(worker_id, label="Worker identity", maximum=100)
        now = self._now()
        lane_last_claim = (
            "(SELECT MAX(h.last_claimed_at) FROM workbench_research_job h "
            "WHERE h.actor_id=q.actor_id AND h.matter_id=q.matter_id)"
        )
        with self._lock, self.connection:
            row = self.connection.execute(
                "SELECT q.job_id FROM workbench_research_job q "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=q.matter_id "
                "WHERE q.state='queued' AND ml.state='active' "
                f"ORDER BY CASE WHEN {lane_last_claim} IS NULL THEN 0 ELSE 1 END,"
                f"{lane_last_claim},q.created_at,q.job_id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            changed = self.connection.execute(
                "UPDATE workbench_research_job SET state='running',stage='planning',"
                "attempts=attempts+1,worker_id=?,cancellation_requested=0,"
                "message='Building the research plan.',started_at=COALESCE(started_at,?),"
                "last_claimed_at=?,finished_at=NULL,updated_at=? WHERE job_id=? AND state='queued'",
                (worker, now, now, now, row["job_id"]),
            ).rowcount
            if changed != 1:
                return None
            claimed = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE job_id=?", (row["job_id"],)
            ).fetchone()
            self._append_research_event_locked(
                row["job_id"], state="running", stage="planning",
                message="Building the research plan.", completed_steps=int(claimed["completed_steps"]),
                total_steps=int(claimed["total_steps"]), created_at=now,
            )
        return self._research_job(claimed)

    def set_research_plan(self, job_id: str, plan: Mapping[str, object], total_steps: int) -> ResearchJobRecord:
        if not _RESEARCH_JOB.fullmatch(job_id or ""):
            raise KeyError(job_id)
        encoded = json.dumps(dict(plan), ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 40_000 or not 1 <= int(total_steps) <= 20:
            raise ValueError("invalid research plan")
        now = self._now()
        with self._lock, self.connection:
            self._reject_full_text_legacy_write_locked(job_id)
            changed = self.connection.execute(
                "UPDATE workbench_research_job SET plan_json=?,total_steps=?,stage='searching',"
                "message='Research plan ready. Finding evidence.',updated_at=? "
                "WHERE job_id=? AND state='running' AND cancellation_requested=0",
                (encoded, int(total_steps), now, job_id),
            ).rowcount
            if changed != 1:
                raise WorkspaceProblem("This research run is no longer active.")
            row = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE job_id=?", (job_id,)
            ).fetchone()
            self._append_research_event_locked(
                job_id, state="running", stage="searching",
                message="Research plan ready. Finding evidence.",
                completed_steps=int(row["completed_steps"]), total_steps=int(row["total_steps"]),
                created_at=now,
            )
        return self._research_job(row)

    def update_research_progress(
        self, job_id: str, *, stage: str, message: str, completed_steps: int,
        candidate_count: int, evidence_count: int,
    ) -> bool:
        if stage not in {"searching", "synthesizing", "verifying"}:
            raise ValueError("invalid research stage")
        value = self._safe_text(message, label="Research status", maximum=240, required=False)
        now = self._now()
        with self._lock, self.connection:
            self._reject_full_text_legacy_write_locked(job_id)
            changed = self.connection.execute(
                "UPDATE workbench_research_job SET stage=?,message=?,completed_steps=?,"
                "candidate_count=?,evidence_count=?,updated_at=? WHERE job_id=? "
                "AND state='running' AND cancellation_requested=0 AND completed_steps<=?",
                (stage, value, int(completed_steps), int(candidate_count), int(evidence_count),
                 now, job_id, int(completed_steps)),
            ).rowcount
            if changed != 1:
                return False
            row = self.connection.execute(
                "SELECT total_steps FROM workbench_research_job WHERE job_id=?", (job_id,)
            ).fetchone()
            self._append_research_event_locked(
                job_id, state="running", stage=stage, message=value,
                completed_steps=int(completed_steps), total_steps=int(row["total_steps"]),
                created_at=now,
            )
        return True

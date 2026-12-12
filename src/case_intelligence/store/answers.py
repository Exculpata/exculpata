"""Answers operations using the caller’s workspace connection and lock."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from typing import Mapping, Sequence
from ..store_records import (
    AnswerEventRecord,
    AnswerJobRecord,
    AnswerNotebookContextRecord,
    MessageRecord,
    WorkspaceProblem,
)


_ANSWER_ACTIVE_STAGES = {"retrieving", "reranking", "generating", "verifying"}

_ANSWER_JOB = re.compile(r"^answer-job-[0-9a-f]{32}$")

_PAYLOAD_LOGGER = logging.getLogger("case_intelligence.workspace_store.payload_budget")

class AnswersStoreMixin:
    def _snapshot_notebook_scope_locked(
        self,
        matter_id: str,
        job_id: str,
        mode: str,
        item_ids: Sequence[str],
        now: str,
    ) -> tuple[AnswerNotebookContextRecord, ...]:
        if mode == "confirmed":
            rows = self._rows(
                "SELECT item_id,item_type,status,title,body,date_label "
                "FROM workbench_notebook_item WHERE matter_id=? AND status='confirmed' "
                "ORDER BY is_pinned DESC,updated_at DESC,item_id DESC LIMIT 50",
                (matter_id,),
            )
        else:
            placeholders = ",".join("?" for _ in item_ids)
            selected = self._rows(
                "SELECT item_id,item_type,status,title,body,date_label "
                "FROM workbench_notebook_item WHERE matter_id=? AND status<>'dismissed' "
                f"AND item_id IN ({placeholders})",
                (matter_id, *item_ids),
            )
            by_id = {row["item_id"]: row for row in selected}
            if len(by_id) != len(item_ids):
                raise WorkspaceProblem(
                    "One or more selected notebook items are no longer available."
                )
            rows = [by_id[item_id] for item_id in item_ids]
        if not rows:
            raise WorkspaceProblem(
                "Choose at least one available notebook item for answer context."
            )
        self.connection.execute(
            "INSERT INTO workbench_answer_notebook_scope(job_id,matter_id,mode,item_count,created_at) "
            "VALUES (?,?,?,?,?)",
            (job_id, matter_id, mode, len(rows), now),
        )
        snapshots: list[AnswerNotebookContextRecord] = []
        for ordinal, row in enumerate(rows, 1):
            material = json.dumps(
                {
                    "item_type": row["item_type"],
                    "status": row["status"],
                    "title": row["title"],
                    "body": row["body"],
                    "date_label": row["date_label"],
                },
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
            self.connection.execute(
                "INSERT INTO workbench_answer_notebook_scope_item("
                "job_id,matter_id,ordinal,notebook_item_id,item_type,status,title,body,"
                "date_label,content_digest) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    job_id, matter_id, ordinal, row["item_id"], row["item_type"],
                    row["status"], row["title"], row["body"], row["date_label"], digest,
                ),
            )
            snapshots.append(
                AnswerNotebookContextRecord(
                    row["item_id"], row["item_type"], row["status"], row["title"],
                    row["body"], row["date_label"], digest,
                )
            )
        return tuple(snapshots)

    def _append_answer_event_locked(
        self,
        job_id: str,
        *,
        state: str,
        stage: str,
        message: str,
        created_at: str,
    ) -> None:
        ordinal = int(
            self.connection.execute(
                "SELECT COALESCE(MAX(ordinal),0)+1 FROM workbench_answer_event WHERE job_id=?",
                (job_id,),
            ).fetchone()[0]
        )
        self.connection.execute(
            "INSERT INTO workbench_answer_event(job_id,ordinal,state,stage,message,created_at) "
            "VALUES (?,?,?,?,?,?)",
            (job_id, ordinal, state, stage, message, created_at),
        )

    def get_answer_job(
        self, matter_id: str, actor_id: str, job_id: str
    ) -> AnswerJobRecord:
        if not _ANSWER_JOB.fullmatch(job_id):
            raise KeyError(job_id)
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM workbench_answer_job WHERE job_id=? AND matter_id=? AND actor_id=?",
                (job_id, matter_id, actor),
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        return self._answer_job(row)

    def answer_events(
        self, matter_id: str, actor_id: str, job_id: str
    ) -> tuple[AnswerEventRecord, ...]:
        self.get_answer_job(matter_id, actor_id, job_id)
        with self._lock:
            rows = self._rows(
                "SELECT job_id,ordinal,state,stage,message,created_at "
                "FROM workbench_answer_event WHERE job_id=? ORDER BY ordinal",
                (job_id,),
            )
        return tuple(self._answer_event(row) for row in rows)

    def latest_answer_job(
        self, matter_id: str, conversation_id: str, actor_id: str
    ) -> AnswerJobRecord | None:
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM workbench_answer_job WHERE matter_id=? AND conversation_id=? "
                "AND actor_id=? ORDER BY created_at DESC,job_id DESC LIMIT 1",
                (matter_id, conversation_id, actor),
            ).fetchone()
        if row is None or row["result_message_id"] is not None:
            return None
        return self._answer_job(row)

    def answer_jobs(
        self, matter_id: str, actor_id: str, *, limit: int = 25
    ) -> tuple[AnswerJobRecord, ...]:
        """Return recent answer work for one authorized matter member.

        The activity center projects only job state and navigation metadata;
        callers must not surface the stored question from these records.
        """

        self.membership(matter_id, actor_id)
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        bounded = min(max(int(limit), 1), 100)
        with self._lock:
            rows = self._rows(
                "SELECT * FROM workbench_answer_job WHERE matter_id=? AND actor_id=? "
                "ORDER BY updated_at DESC,job_id DESC LIMIT ?",
                (matter_id, actor, bounded),
            )
        return tuple(self._answer_job(row) for row in rows)

    def answer_jobs_for_actor(
        self, actor_id: str, *, limit: int = 150
    ) -> tuple[AnswerJobRecord, ...]:
        """Return recent personal answer work across active memberships."""

        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        bounded = min(max(int(limit), 1), 500)
        with self._lock:
            rows = self._rows(
                "SELECT j.* FROM workbench_answer_job j "
                "JOIN workbench_effective_membership mm ON mm.matter_id=j.matter_id "
                "AND mm.principal_id=? AND mm.state='active' "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=j.matter_id "
                "AND ml.state='active' "
                "WHERE j.actor_id=? ORDER BY j.updated_at DESC,j.job_id DESC LIMIT ?",
                (actor, actor, bounded),
            )
        return tuple(self._answer_job(row) for row in rows)

    def recover_running_answer_jobs(self) -> int:
        """Requeue interrupted work, or complete an already-requested cancellation."""

        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            rows = self._rows(
                "SELECT job_id,cancellation_requested FROM workbench_answer_job "
                "WHERE state='running' AND matter_id IN (SELECT matter_id FROM workbench_matter_lifecycle WHERE state='active') ORDER BY created_at,job_id"
            )
            for row in rows:
                if int(row["cancellation_requested"]):
                    state = "cancelled"
                    stage = "cancelled"
                    message = "Cancelled during restart recovery."
                    self.connection.execute(
                        "UPDATE workbench_answer_job SET state=?,stage=?,message=?,worker_id=NULL,"
                        "finished_at=?,updated_at=? WHERE job_id=? AND state='running'",
                        (state, stage, message, now, now, row["job_id"]),
                    )
                else:
                    state = "queued"
                    stage = "queued"
                    message = "Queued again after the workbench restarted."
                    self.connection.execute(
                        "UPDATE workbench_answer_job SET state=?,stage=?,message=?,worker_id=NULL,"
                        "started_at=NULL,finished_at=NULL,updated_at=? "
                        "WHERE job_id=? AND state='running'",
                        (state, stage, message, now, row["job_id"]),
                    )
                self._append_answer_event_locked(
                    row["job_id"],
                    state=state,
                    stage=stage,
                    message=message,
                    created_at=now,
                )
        return len(rows)

    def claim_answer_job(self, worker_id: str) -> AnswerJobRecord | None:
        """Claim fairly across actor-and-matter lanes, serializing conversations."""

        worker = self._safe_text(worker_id, label="Worker identity", maximum=100)
        now = self._now()
        lane_last_claim = (
            "(SELECT MAX(h.last_claimed_at) FROM workbench_answer_job h "
            "WHERE h.actor_id=q.actor_id AND h.matter_id=q.matter_id)"
        )
        with self._lock, self.connection:
            row = self.connection.execute(
                "SELECT q.job_id FROM workbench_answer_job q "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=q.matter_id "
                "WHERE q.state='queued' AND ml.state='active' "
                "AND NOT EXISTS (SELECT 1 FROM workbench_answer_job r "
                "WHERE r.conversation_id=q.conversation_id AND r.state='running') "
                f"ORDER BY CASE WHEN {lane_last_claim} IS NULL THEN 0 ELSE 1 END, "
                f"{lane_last_claim},q.created_at,q.job_id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            changed = self.connection.execute(
                "UPDATE workbench_answer_job SET state='running',stage='queued',"
                "attempts=attempts+1,worker_id=?,cancellation_requested=0,"
                "message='Starting this request.',started_at=?,last_claimed_at=?,"
                "finished_at=NULL,updated_at=? WHERE job_id=? AND state='queued'",
                (worker, now, now, now, row["job_id"]),
            ).rowcount
            if changed != 1:
                return None
            self._append_answer_event_locked(
                row["job_id"],
                state="running",
                stage="queued",
                message="Answering has started.",
                created_at=now,
            )
            claimed = self.connection.execute(
                "SELECT * FROM workbench_answer_job WHERE job_id=?", (row["job_id"],)
            ).fetchone()
        return self._answer_job(claimed)

    def update_answer_job_stage(self, job_id: str, stage: str, message: str) -> bool:
        if not _ANSWER_JOB.fullmatch(job_id):
            raise KeyError(job_id)
        if stage not in _ANSWER_ACTIVE_STAGES:
            raise ValueError("invalid active answer stage")
        value = self._safe_text(
            message, label="Answer status", maximum=240, required=False
        )
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_answer_job SET stage=?,message=?,updated_at=? "
                "WHERE job_id=? AND state='running' AND cancellation_requested=0",
                (stage, value, now, job_id),
            ).rowcount
            if changed == 1:
                self._append_answer_event_locked(
                    job_id,
                    state="running",
                    stage=stage,
                    message=value,
                    created_at=now,
                )
                return True
            row = self.connection.execute(
                "SELECT state,cancellation_requested FROM workbench_answer_job WHERE job_id=?",
                (job_id,),
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        if int(row["cancellation_requested"]) or row["state"] == "cancelled":
            return False
        raise WorkspaceProblem("This answer request is no longer running.")

    def answer_cancellation_requested(self, job_id: str) -> bool:
        if not _ANSWER_JOB.fullmatch(job_id):
            raise KeyError(job_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT cancellation_requested,state FROM workbench_answer_job WHERE job_id=?",
                (job_id,),
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        return bool(row["cancellation_requested"] or row["state"] == "cancelled")

    def finish_answer_job(
        self,
        job_id: str,
        *,
        content: str,
        payload: Mapping[str, object],
    ) -> MessageRecord | None:
        """Commit one assistant message and success state atomically."""

        value = self._derived_text(
            content, label="Answer", maximum=20_000, multiline=True
        )
        encoded = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":"))
        section_sizes: list[str] = []
        for section_key in (
            "claims",
            "search_leads",
            "source_matches",
            "source_coverage",
            "search_coverage",
            "search_subqueries",
            "review_scope",
        ):
            if section_key in payload and payload[section_key] is not None:
                section_sizes.append(
                    f"{section_key}={len(json.dumps(payload[section_key], ensure_ascii=False, separators=(',', ':')))}"
                )
        ca_section = payload.get("case_assistant")
        if isinstance(ca_section, Mapping):
            for sub_key in ("receipts", "proposals", "trace", "gaps", "competing_accounts", "verification_diagnostics"):
                if sub_key in ca_section and ca_section[sub_key] is not None:
                    section_sizes.append(
                        f"case_assistant.{sub_key}={len(json.dumps(ca_section[sub_key], ensure_ascii=False, separators=(',', ':')))}"
                    )
        if len(encoded) > 100_000:
            _PAYLOAD_LOGGER.warning(
                "finish_answer_job rejected oversized payload: total_chars=%d limit=100000 sections=[%s]",
                len(encoded),
                " ".join(section_sizes) if section_sizes else "unstructured",
            )
            raise WorkspaceProblem(
                "The answer and its source details exceed the save limit. "
                "Ask a narrower question or select fewer sources; existing work is retained."
            )
        _PAYLOAD_LOGGER.info(
            "finish_answer_job payload size: total_chars=%d sections=[%s]",
            len(encoded),
            " ".join(section_sizes) if section_sizes else "unstructured",
        )
        now = self._now()
        with self._lock, self.connection:
            job = self.connection.execute(
                "SELECT * FROM workbench_answer_job WHERE job_id=?", (job_id,)
            ).fetchone()
            if job is None:
                raise KeyError(job_id)
            if payload.get('recorded_context_job'):
                if payload['recorded_context_job'] != job_id or payload.get('recorded_context_attempt') != job['attempts']:
                    raise WorkspaceProblem('This answer worker was superseded before saving.')
            if job["state"] == "succeeded" and job["result_message_id"]:
                row = self.connection.execute(
                    "SELECT message_id,conversation_id,ordinal,role,content,payload_json,created_at "
                    "FROM workbench_message WHERE message_id=?",
                    (job["result_message_id"],),
                ).fetchone()
                if row is None:
                    raise RuntimeError("completed answer message is missing")
                return MessageRecord(
                    row["message_id"],
                    row["conversation_id"],
                    int(row["ordinal"]),
                    row["role"],
                    row["content"],
                    json.loads(row["payload_json"]),
                    row["created_at"],
                )
            if job["state"] != "running":
                raise WorkspaceProblem("This answer request is no longer running.")
            if int(job["cancellation_requested"]):
                self.connection.execute(
                    "UPDATE workbench_answer_job SET state='cancelled',stage='cancelled',"
                    "message='Answer cancelled.',worker_id=NULL,finished_at=?,updated_at=? "
                    "WHERE job_id=? AND state='running'",
                    (now, now, job_id),
                )
                self._append_answer_event_locked(
                    job_id,
                    state="cancelled",
                    stage="cancelled",
                    message="Answer cancelled.",
                    created_at=now,
                )
                return None
            authorized = self.connection.execute(
                "SELECT 1 FROM workbench_effective_membership membership "
                "JOIN workbench_principal principal "
                "ON principal.principal_id=membership.principal_id "
                "JOIN workbench_matter_lifecycle lifecycle "
                "ON lifecycle.matter_id=membership.matter_id "
                "WHERE membership.matter_id=? AND membership.principal_id=? "
                "AND membership.state='active' AND principal.active=1 "
                "AND lifecycle.state='active'",
                (job["matter_id"], job["actor_id"]),
            ).fetchone()
            if authorized is None:
                raise WorkspaceProblem(
                    "Access to this matter was removed before the answer could be saved."
                )
            ordinal = int(
                self.connection.execute(
                    "SELECT COALESCE(MAX(ordinal),0)+1 FROM workbench_message "
                    "WHERE conversation_id=?",
                    (job["conversation_id"],),
                ).fetchone()[0]
            )
            message_id = f"message-{uuid.uuid4().hex}"
            self.connection.execute(
                "INSERT INTO workbench_message(message_id,conversation_id,ordinal,role,content,payload_json,created_at) "
                "VALUES (?,?,?,'assistant',?,?,?)",
                (message_id, job["conversation_id"], ordinal, value, encoded, now),
            )
            changed = self.connection.execute(
                "UPDATE workbench_answer_job SET state='succeeded',stage='complete',"
                "message='Answer ready.',worker_id=NULL,result_message_id=?,finished_at=?,updated_at=? "
                "WHERE job_id=? AND state='running' AND cancellation_requested=0",
                (message_id, now, now, job_id),
            ).rowcount
            if changed != 1:
                raise RuntimeError("answer completion state changed unexpectedly")
            self._append_answer_event_locked(
                job_id,
                state="succeeded",
                stage="complete",
                message="Answer ready.",
                created_at=now,
            )
            self.connection.execute(
                "UPDATE workbench_conversation SET updated_at=? WHERE conversation_id=?",
                (now, job["conversation_id"]),
            )
            self.connection.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?",
                (now, job["matter_id"]),
            )
        return MessageRecord(
            message_id,
            job["conversation_id"],
            ordinal,
            "assistant",
            value,
            dict(payload),
            now,
        )

    def fail_answer_job(self, job_id: str, message: str, *, expected_attempt: int | None = None) -> AnswerJobRecord:
        value = self._safe_text(
            message, label="Answer status", maximum=240, required=False
        ) or "The answer could not be completed. Try again."
        now = self._now()
        with self._lock, self.connection:
            row = self.connection.execute(
                "SELECT * FROM workbench_answer_job WHERE job_id=?", (job_id,)
            ).fetchone()
            if row is None:
                raise KeyError(job_id)
            if expected_attempt is not None and row['attempts'] != expected_attempt:
                return self._answer_job(row)
            if row["state"] != "running":
                return self._answer_job(row)
            cancelled = bool(row["cancellation_requested"])
            state = "cancelled" if cancelled else "failed"
            stage = "cancelled" if cancelled else "failed"
            final_message = "Answer cancelled." if cancelled else value
            self.connection.execute(
                "UPDATE workbench_answer_job SET state=?,stage=?,message=?,worker_id=NULL,"
                "finished_at=?,updated_at=? WHERE job_id=? AND state='running'",
                (state, stage, final_message, now, now, job_id),
            )
            self._append_answer_event_locked(
                job_id,
                state=state,
                stage=stage,
                message=final_message,
                created_at=now,
            )
            updated = self.connection.execute(
                "SELECT * FROM workbench_answer_job WHERE job_id=?", (job_id,)
            ).fetchone()
        return self._answer_job(updated)

    def cancel_answer_job(
        self, matter_id: str, actor_id: str, job_id: str
    ) -> AnswerJobRecord:
        self.get_answer_job(matter_id, actor_id, job_id)
        now = self._now()
        with self._lock, self.connection:
            current = self.connection.execute(
                "SELECT * FROM workbench_answer_job WHERE job_id=? AND matter_id=? AND actor_id=?",
                (job_id, matter_id, actor_id),
            ).fetchone()
            if current["state"] == "cancelled":
                return self._answer_job(current)
            if current["state"] == "queued":
                state = "cancelled"
                stage = "cancelled"
                message = "Answer cancelled before it started."
                finished_at = now
            elif current["state"] == "running":
                state = "running"
                stage = "cancelling"
                message = "Cancelling after the current answer step."
                finished_at = None
            else:
                raise WorkspaceProblem("This answer request can no longer be cancelled.")
            self.connection.execute(
                "UPDATE workbench_answer_job SET state=?,stage=?,message=?,"
                "cancellation_requested=1,finished_at=?,updated_at=? WHERE job_id=?",
                (state, stage, message, finished_at, now, job_id),
            )
            self._append_answer_event_locked(
                job_id,
                state=state,
                stage=stage,
                message=message,
                created_at=now,
            )
            updated = self.connection.execute(
                "SELECT * FROM workbench_answer_job WHERE job_id=?", (job_id,)
            ).fetchone()
        return self._answer_job(updated)

    def retry_answer_job(
        self, matter_id: str, actor_id: str, job_id: str
    ) -> AnswerJobRecord:
        self.get_answer_job(matter_id, actor_id, job_id)
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.membership(matter_id, actor_id)
            current = self.connection.execute(
                "SELECT * FROM workbench_answer_job WHERE job_id=? AND matter_id=? AND actor_id=?",
                (job_id, matter_id, actor_id),
            ).fetchone()
            if current is None:
                raise KeyError(job_id)
            if current["state"] in {"queued", "running"}:
                return self._answer_job(current)
            if current["state"] not in {"failed", "cancelled"}:
                raise WorkspaceProblem("This completed answer does not need to be retried.")
            active_answer = self.connection.execute(
                "SELECT 1 FROM workbench_answer_job WHERE conversation_id=? "
                "AND matter_id=? AND job_id<>? AND state IN ('queued','running') LIMIT 1",
                (current["conversation_id"], matter_id, job_id),
            ).fetchone()
            if active_answer is not None:
                raise WorkspaceProblem(
                    "This conversation already has an answer in progress."
                )
            active_research = self.connection.execute(
                "SELECT 1 FROM workbench_research_job WHERE conversation_id=? "
                "AND matter_id=? AND state IN ('queued','running') LIMIT 1",
                (current["conversation_id"], matter_id),
            ).fetchone()
            if active_research is not None:
                raise WorkspaceProblem(
                    "A broader investigation is still working in this conversation. "
                    "Wait for it to return before asking a follow-up."
                )
            self.connection.execute(
                "UPDATE workbench_answer_job SET state='queued',stage='queued',"
                "message='Request queued to try again.',worker_id=NULL,cancellation_requested=0,"
                "started_at=NULL,finished_at=NULL,updated_at=? WHERE job_id=?",
                (now, job_id),
            )
            self._append_answer_event_locked(
                job_id,
                state="queued",
                stage="queued",
                message="Request queued to try again.",
                created_at=now,
            )
            updated = self.connection.execute(
                "SELECT * FROM workbench_answer_job WHERE job_id=?", (job_id,)
            ).fetchone()
        return self._answer_job(updated)

    def answer_queue_position(
        self, matter_id: str, actor_id: str, job_id: str
    ) -> int | None:
        job = self.get_answer_job(matter_id, actor_id, job_id)
        if job.state != "queued":
            return None
        lane_last_claim = (
            "(SELECT MAX(h.last_claimed_at) FROM workbench_answer_job h "
            "WHERE h.actor_id=q.actor_id AND h.matter_id=q.matter_id)"
        )
        with self._lock:
            rows = self._rows(
                "SELECT q.job_id FROM workbench_answer_job q WHERE q.state='queued' "
                f"ORDER BY CASE WHEN {lane_last_claim} IS NULL THEN 0 ELSE 1 END, "
                f"{lane_last_claim},q.created_at,q.job_id"
            )
        return next(
            (position for position, row in enumerate(rows, 1) if row["job_id"] == job_id),
            None,
        )

    def answer_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._rows(
                "SELECT state,COUNT(*) AS count FROM workbench_answer_job GROUP BY state"
            )
        counts = {
            state: 0
            for state in ("queued", "running", "succeeded", "failed", "cancelled")
        }
        counts.update({row["state"]: int(row["count"]) for row in rows})
        return counts

    # Durable Deep Research -------------------------------------------------

    def _check_answer_conversation_locked(self, matter_id, job_id):
        job_row = self.connection.execute(
            'SELECT conversation_id FROM workbench_answer_job WHERE job_id=? AND matter_id=?',
            (job_id, matter_id)).fetchone()
        if job_row is None:
            raise KeyError(job_id)
        self.get_conversation_any(matter_id, job_row[0])

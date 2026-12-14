"""Attempt fences, checkpoints, terminal results and retries for durable research."""
from __future__ import annotations

import json
import uuid
from typing import Callable, Mapping
from ..store_records import ResearchJobRecord, WorkspaceProblem, is_full_text_synthesis
from .research import _RESEARCH_JOB


class ResearchAttemptMixin:
    def restart_research_checkpoint(self, job_id: str, *, checkpoint: Mapping[str, object] | None = None) -> bool:
        """Atomically replace stale findings and reset progress, retaining accounting."""
        if not _RESEARCH_JOB.fullmatch(job_id or ""):
            raise KeyError(job_id)
        now = self._now()
        message = "Source coverage changed or was not recorded. Repeating the evidence searches."
        encoded = json.dumps(dict(checkpoint or {}), ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 2_000_000:
            raise ValueError("research checkpoint is too large")
        with self._lock, self.connection:
            self._reject_full_text_legacy_write_locked(job_id)
            changed = self.connection.execute(
                "UPDATE workbench_research_job SET result_json=?,completed_steps=0,"
                "candidate_count=0,evidence_count=0,stage='searching',message=?,updated_at=? "
                "WHERE job_id=? AND state='running' AND cancellation_requested=0",
                (encoded, message, now, job_id),
            ).rowcount
            if changed != 1:
                return False
            row = self.connection.execute(
                "SELECT total_steps FROM workbench_research_job WHERE job_id=?", (job_id,),
            ).fetchone()
            self._append_research_event_locked(
                job_id, state="running", stage="searching", message=message,
                completed_steps=0, total_steps=int(row["total_steps"]), created_at=now,
            )
        return True

    def _reject_full_text_legacy_write_locked(self, job_id: str) -> None:
        row = self.connection.execute(
            "SELECT plan_json,result_json FROM workbench_research_job WHERE job_id=?", (job_id,),
        ).fetchone()
        if row is not None and is_full_text_synthesis(json.loads(row["plan_json"]), json.loads(row["result_json"])):
            raise WorkspaceProblem("Use the versioned full-text synthesis workflow to preserve its input and charged work.")

    def _validate_research_attempt_locked(self, job: ResearchJobRecord, *, stopping: bool = False) -> None:
        """Caller owns the write transaction; delayed workers cannot mutate a retry."""
        current = self.connection.execute(
            "SELECT * FROM workbench_research_job WHERE job_id=?", (job.job_id,),
        ).fetchone()
        if (current is None or current["matter_id"] != job.matter_id
                or current["actor_id"] != job.actor_id or current["state"] != "running"
                or current["attempts"] != job.attempts or current["worker_id"] != job.worker_id
                or (current["cancellation_requested"] and not stopping)):
            raise WorkspaceProblem("This synthesis attempt is no longer active.")
        if not stopping:
            self.membership(job.matter_id, job.actor_id)

    def checkpoint_research_job(
        self, job_id: str, result: Mapping[str, object], *,
        expected_job: ResearchJobRecord | None = None,
        validate_locked: Callable[[], None] | None = None,
    ) -> ResearchJobRecord:
        """Persist resumable pass output without marking the run complete."""

        encoded = json.dumps(dict(result), ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 2_000_000:
            raise ValueError("research checkpoint is too large")
        now = self._now()
        with self._lock, self.connection:
            if expected_job is not None:
                if expected_job.job_id != job_id:
                    raise WorkspaceProblem("The synthesis attempt does not match this job.")
                self.connection.execute("BEGIN IMMEDIATE")
                self._validate_research_attempt_locked(expected_job)
            current = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE job_id=?", (job_id,),
            ).fetchone()
            if current is not None and (is_full_text_synthesis(json.loads(current["plan_json"]), json.loads(current["result_json"]))
                    or is_full_text_synthesis(None, result)):
                if expected_job is None or validate_locked is None:
                    raise WorkspaceProblem("Full-text synthesis checkpoints require a validated active attempt.")
                from ..synthesis_input import validate_job_input
                current_job = self._research_job(current)
                validate_job_input(current_job)
                validate_job_input(current_job, result)
            if expected_job is not None:
                if validate_locked is not None:
                    validate_locked()
            changed = self.connection.execute(
                "UPDATE workbench_research_job SET result_json=?,updated_at=? WHERE job_id=? "
                "AND state='running' AND cancellation_requested=0",
                (encoded, now, job_id),
            ).rowcount
            if changed != 1:
                raise WorkspaceProblem("This research run is no longer active.")
            if expected_job is not None:
                state = result.get("hierarchical_synthesis", {})
                self.connection.execute(
                    "UPDATE workbench_research_job SET stage='synthesizing',completed_steps=1,message=? WHERE job_id=?",
                    (f"Saved {len(state.get('issue', []))} issue groups and {len(state.get('matter', []))} matter sections; "
                     f"{state.get('requests_spent', 0)} generation requests charged.", job_id),
                )
            row = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE job_id=?", (job_id,)
            ).fetchone()
        return self._research_job(row)

    def research_cancellation_requested(self, job_id: str) -> bool:
        if not _RESEARCH_JOB.fullmatch(job_id or ""):
            raise KeyError(job_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT cancellation_requested,state FROM workbench_research_job WHERE job_id=?",
                (job_id,),
            ).fetchone()
        if row is None:
            raise KeyError(job_id)
        return bool(row["cancellation_requested"] or row["state"] == "cancelled")

    def finish_research_job(self, job_id: str, result: Mapping[str, object], *,
            expected_job: ResearchJobRecord | None = None,
            validate_locked: Callable[[], None] | None = None) -> ResearchJobRecord:
        result = dict(result)
        result.pop("_retrieval_source_fingerprint", None)
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 2_000_000:
            raise ValueError("research result is too large")
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            if expected_job is not None:
                if expected_job.job_id != job_id:
                    raise WorkspaceProblem("The synthesis attempt does not match this job.")
                self._validate_research_attempt_locked(expected_job)
                if validate_locked is not None:
                    validate_locked()
            row = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE job_id=?", (job_id,)
            ).fetchone()
            if row is None:
                raise KeyError(job_id)
            if (is_full_text_synthesis(json.loads(row["plan_json"]), json.loads(row["result_json"]))
                    or is_full_text_synthesis(None, result)):
                if expected_job is None or validate_locked is None:
                    raise WorkspaceProblem("Full-text synthesis completion requires a validated active attempt.")
                from ..synthesis_input import validate_job_input
                current_job = self._research_job(row)
                validate_job_input(current_job)
                validate_job_input(current_job, result)
            if row["state"] == "succeeded":
                return self._research_job(row)
            if row["state"] != "running":
                raise WorkspaceProblem("This research run is no longer active.")
            if int(row["cancellation_requested"]):
                return self.fail_research_job(job_id, "Research cancelled.")
            authorized = self.connection.execute(
                "SELECT 1 FROM workbench_effective_membership membership "
                "JOIN workbench_principal principal "
                "ON principal.principal_id=membership.principal_id "
                "JOIN workbench_matter_lifecycle lifecycle "
                "ON lifecycle.matter_id=membership.matter_id "
                "WHERE membership.matter_id=? AND membership.principal_id=? "
                "AND membership.state='active' AND principal.active=1 "
                "AND lifecycle.state='active'",
                (row["matter_id"], row["actor_id"]),
            ).fetchone()
            if authorized is None:
                raise WorkspaceProblem(
                    "Access to this matter was removed before the investigation result could be saved."
                )
            if row["source_set_id"] is not None:
                try:
                    scope = self.source_set_document_ids(row["matter_id"], row["source_set_id"])
                except KeyError as exc:
                    raise WorkspaceProblem("The selected source set is no longer available.") from exc
                evidence = result.get("evidence")
                if not isinstance(evidence, list) or any(
                    not isinstance(item, Mapping) or item.get("document_id") not in scope
                    for item in evidence
                ):
                    raise WorkspaceProblem(
                        "A cited source left the selected set before the investigation could be saved."
                    )
            result_message_id = row["result_message_id"]
            conversation_id = row["conversation_id"]
            if conversation_id is not None and result_message_id is None:
                conversation = self.connection.execute(
                    "SELECT 1 FROM workbench_conversation c "
                    "JOIN workbench_conversation_organization o "
                    "ON o.conversation_id=c.conversation_id "
                    "WHERE c.conversation_id=? AND c.matter_id=? AND o.state='active'",
                    (conversation_id, row["matter_id"]),
                ).fetchone()
                if conversation is None:
                    raise WorkspaceProblem(
                        "The conversation for this research result is no longer available."
                    )
                answer = result.get("answer")
                payload = dict(answer) if isinstance(answer, Mapping) else {}
                summary = self._derived_text(
                    str(result.get("summary") or "Investigation complete."),
                    label="Research result",
                    maximum=20_000,
                    multiline=True,
                )
                if payload.get("kind") not in {"generated", "not-supported"}:
                    payload = {
                        "kind": "not-supported",
                        "missing_information": summary,
                    }
                payload.update(
                    {
                        "workflow": "research",
                        "research_job_id": job_id,
                        "research_title": str(row["title"]),
                        "coverage": dict(result.get("coverage") or {})
                        if isinstance(result.get("coverage"), Mapping)
                        else {},
                    }
                )
                payload_json = json.dumps(
                    payload, ensure_ascii=False, separators=(",", ":")
                )
                if len(payload_json) > 100_000:
                    raise ValueError("research conversation payload is too large")
                result_message_id = f"message-{uuid.uuid4().hex}"
                ordinal = int(
                    self.connection.execute(
                        "SELECT COALESCE(MAX(ordinal),0)+1 FROM workbench_message "
                        "WHERE conversation_id=?",
                        (conversation_id,),
                    ).fetchone()[0]
                )
                self.connection.execute(
                    "INSERT INTO workbench_message(message_id,conversation_id,ordinal,role,"
                    "content,payload_json,created_at) VALUES (?,?,?,'assistant',?,?,?)",
                    (
                        result_message_id,
                        conversation_id,
                        ordinal,
                        summary,
                        payload_json,
                        now,
                    ),
                )
                self._touch_conversation_locked(row["matter_id"], conversation_id)
            self.connection.execute(
                "UPDATE workbench_research_job SET state='succeeded',stage='complete',"
                "result_json=?,completed_steps=total_steps,message='Research ready.',worker_id=NULL,"
                "result_message_id=?,finished_at=?,updated_at=? "
                "WHERE job_id=? AND state='running'",
                (encoded, result_message_id, now, now, job_id),
            )
            completed = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE job_id=?", (job_id,)
            ).fetchone()
            self._append_research_event_locked(
                job_id, state="succeeded", stage="complete", message="Research ready.",
                completed_steps=int(completed["completed_steps"]), total_steps=int(completed["total_steps"]),
                created_at=now,
            )
            self.connection.execute(
                "UPDATE workbench_matter SET updated_at=? WHERE matter_id=?",
                (now, completed["matter_id"]),
            )
        return self._research_job(completed)

    def fail_research_job(self, job_id: str, message: str, *,
            expected_job: ResearchJobRecord | None = None) -> ResearchJobRecord:
        value = self._safe_text(message, label="Research status", maximum=240, required=False)
        now = self._now()
        with self._lock, self.connection:
            if expected_job is None:
                self._reject_full_text_legacy_write_locked(job_id)
            if expected_job is not None:
                if expected_job.job_id != job_id:
                    raise WorkspaceProblem("The synthesis attempt does not match this job.")
                self.connection.execute("BEGIN IMMEDIATE")
                self._validate_research_attempt_locked(expected_job, stopping=True)
            row = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE job_id=?", (job_id,)
            ).fetchone()
            if row is None:
                raise KeyError(job_id)
            if row["state"] != "running":
                return self._research_job(row)
            cancelled = bool(row["cancellation_requested"]) or value == "Research cancelled."
            state, stage = ("cancelled", "cancelled") if cancelled else ("failed", "failed")
            final_message = "Research cancelled." if cancelled else (value or "Research could not be completed.")
            result = json.loads(row["result_json"] or "{}")
            result["stop_reason"] = state
            encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            self.connection.execute(
                "UPDATE workbench_research_job SET result_json=?,state=?,stage=?,message=?,worker_id=NULL,"
                "finished_at=?,updated_at=? WHERE job_id=? AND state='running'",
                (encoded, state, stage, final_message, now, now, job_id),
            )
            updated = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE job_id=?", (job_id,)
            ).fetchone()
            self._append_research_event_locked(
                job_id, state=state, stage=stage, message=final_message,
                completed_steps=int(updated["completed_steps"]), total_steps=int(updated["total_steps"]),
                created_at=now,
            )
        return self._research_job(updated)

    def cancel_research_job(self, matter_id: str, actor_id: str, job_id: str) -> ResearchJobRecord:
        job = self.research_job(matter_id, actor_id, job_id)
        if job.actor_id != actor_id:
            raise WorkspaceProblem("Only the reviewer who started this run can cancel it.")
        now = self._now()
        with self._lock, self.connection:
            # Take the database write lock before reloading the checkpoint.
            # Otherwise another store can save a charged request or node after
            # this read and cancellation can overwrite it with stale JSON.
            self.connection.execute("BEGIN IMMEDIATE")
            job = self.research_job(matter_id, actor_id, job_id)
            if job.state == "queued":
                state, stage, message, finished = "cancelled", "cancelled", "Research cancelled before it started.", now
            elif job.state == "running":
                state, stage, message, finished = "running", "cancelling", "Cancelling after the current research step.", None
            elif job.state == "cancelled":
                return job
            else:
                raise WorkspaceProblem("This research run can no longer be cancelled.")
            result = dict(job.result)
            if state == "cancelled":
                result["stop_reason"] = "cancelled_before_start"
            encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            self.connection.execute(
                "UPDATE workbench_research_job SET result_json=?,state=?,stage=?,message=?,"
                "cancellation_requested=1,finished_at=?,updated_at=? WHERE job_id=?",
                (encoded, state, stage, message, finished, now, job_id),
            )
            self._append_research_event_locked(
                job_id, state=state, stage=stage, message=message,
                completed_steps=job.completed_steps, total_steps=job.total_steps, created_at=now,
            )
            row = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE job_id=?", (job_id,)
            ).fetchone()
        return self._research_job(row)

    def retry_research_job(self, matter_id: str, actor_id: str, job_id: str, *, additional_passes: int = 0, expected_passes: int | None = None, checkpoint_is_stale: Callable[[ResearchJobRecord], bool] | None = None, validate_locked: Callable[[ResearchJobRecord], None] | None = None) -> ResearchJobRecord:
        """Retry with an optional source-frozen locator validator for current data."""
        from ..review_budget import ReviewBudget
        if type(additional_passes) is not int or not 0 <= additional_passes <= 5:
            raise WorkspaceProblem("Choose between one and five additional passes.")
        job = self.research_job(matter_id, actor_id, job_id)
        if job.actor_id != actor_id:
            raise WorkspaceProblem("Only the reviewer who started this run can retry it.")
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.membership(matter_id, actor_id)
            current = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE job_id=? "
                "AND matter_id=? AND actor_id=?",
                (job_id, matter_id, actor_id),
            ).fetchone()
            if current is None:
                raise KeyError(job_id)
            full_text = is_full_text_synthesis(json.loads(current["plan_json"]), json.loads(current["result_json"]))
            if full_text:
                from ..synthesis_input import validate_job_input
                validate_job_input(self._research_job(current))
                if validate_locked is None:
                    raise WorkspaceProblem("Resuming synthesis requires validation of its frozen input.")
                if additional_passes or current["state"] == "succeeded":
                    raise WorkspaceProblem("This synthesis cannot gain new scope or budget. Start a new synthesis from a terminal review.")
            if validate_locked is not None:
                validate_locked(self._research_job(current))
            if current["state"] in {"queued", "running"}:
                if additional_passes:
                    queued_plan = json.loads(current["plan_json"])
                    if (type(expected_passes) is not int or queued_plan.get("retry_request") !=
                            {"additional_passes": additional_passes, "expected_passes": expected_passes}):
                        raise WorkspaceProblem("This investigation is already active with different extension details. Reload before adding more work.")
                return self._research_job(current)
            if current["state"] not in {"failed", "cancelled", "succeeded"}:
                raise WorkspaceProblem(
                    "This completed research run does not need to be retried."
                )
            # Completed results remain immutable targets for conversation links.
            continuation_key = "continuation-" + job_id
            if current["state"] == "succeeded":
                existing = self.connection.execute(
                    "SELECT * FROM workbench_research_job WHERE matter_id=? AND actor_id=? AND idempotency_key=?",
                    (matter_id, actor_id, continuation_key),
                ).fetchone()
                if existing is not None:
                    parent_plan = json.loads(current["plan_json"])
                    continuation_plan = json.loads(existing["plan_json"])
                    extension_index = len(parent_plan.get("extensions", []))
                    extensions = continuation_plan.get("extensions", [])
                    recorded_request = continuation_plan.get("continuation_request")
                    if recorded_request is None and len(extensions) > extension_index:
                        recorded_request = {"additional_passes": extensions[extension_index].get("additional_passes"),
                                            "expected_passes": parent_plan.get("budget", {}).get("effective", {}).get("passes")}
                    if (type(expected_passes) is not int
                            or recorded_request != {"additional_passes": additional_passes, "expected_passes": expected_passes}):
                        raise WorkspaceProblem("This run already has a continuation with different extension details. Reload before adding more work.")
                    return self._research_job(existing)
            if current["source_set_id"] is not None:
                try:
                    scope = self.source_set_document_ids(matter_id, current["source_set_id"])
                except KeyError as exc:
                    raise WorkspaceProblem("This source set is no longer available. Start a new investigation with an available scope.") from exc
                if not scope:
                    raise WorkspaceProblem("This source set is empty. Add sources before rebuilding or extending the investigation.")
            conversation_id = current["conversation_id"]
            if conversation_id is not None:
                active_answer = self.connection.execute(
                    "SELECT 1 FROM workbench_answer_job WHERE conversation_id=? "
                    "AND matter_id=? AND state IN ('queued','running') LIMIT 1",
                    (conversation_id, matter_id),
                ).fetchone()
                active_research = self.connection.execute(
                    "SELECT 1 FROM workbench_research_job WHERE conversation_id=? "
                    "AND matter_id=? AND job_id<>? "
                    "AND state IN ('queued','running') LIMIT 1",
                    (conversation_id, matter_id, job_id),
                ).fetchone()
                if active_answer is not None or active_research is not None:
                    raise WorkspaceProblem(
                        "This conversation already has review work in progress."
                    )
            plan = json.loads(current["plan_json"])
            result = json.loads(current["result_json"])
            adaptive = plan.get("planner_version") == 1
            stale = adaptive and (
                checkpoint_is_stale(self._research_job(current)) if checkpoint_is_stale is not None else
                bool(result.get("passes")) and result.get("retrieval_source_fingerprint") != self.source_availability_fingerprint(matter_id, current["source_set_id"])
            )
            if current["state"] == "succeeded" and not additional_passes:
                if not stale:
                    raise WorkspaceProblem("This completed research run does not need to be retried.")
                limits = plan["budget"]["effective"]
                if type(expected_passes) is not int or expected_passes != limits["passes"]:
                    raise WorkspaceProblem("The investigation budget changed. Reload before rebuilding its checkpoint.")
                spent = len(result.get("passes", [])) + int(result.get("discarded_passes", 0))
                if spent >= limits["passes"] or float(result.get("search_elapsed_seconds", 0)) >= limits["search_seconds"]:
                    raise WorkspaceProblem("Rebuilding needs additional search budget. Choose an extension or start a new investigation.")
            if additional_passes and not adaptive:
                raise WorkspaceProblem("Start a new investigation to use evidence-driven searches.")
            if full_text:
                # The versioned input and hierarchy carry the immutable basis,
                # first-start deadline, saved nodes and lifetime charged calls.
                result.pop("stop_reason", None)
                completed, total = int(current["completed_steps"]), int(current["total_steps"])
            elif adaptive:
                plan["retry_request"] = {"additional_passes": additional_passes, "expected_passes": expected_passes}
                if additional_passes:
                    if not stale and not result.get("pending_searches") and not result.get("seed_search_pending"):
                        raise WorkspaceProblem("No unsearched source-backed proposals remain. Start a new question.")
                    limits = dict(plan["budget"]["effective"])
                    if type(expected_passes) is not int or expected_passes != limits["passes"]:
                        raise WorkspaceProblem("The investigation budget changed. Reload before adding more work.")
                    limits["passes"] += additional_passes
                    limits["search_seconds"] += additional_passes * 180
                    try:
                        budget = ReviewBudget(**limits)
                    except ValueError as exc:
                        raise WorkspaceProblem("An investigation can use at most 15 passes and 45 search minutes. Start a new investigation.") from exc
                    if not stale and len(result.get("evidence", [])) >= budget.unique_evidence:
                        raise WorkspaceProblem("The evidence budget is full. Start a new investigation.")
                    if float(result.get("search_elapsed_seconds", 0)) >= budget.search_seconds:
                        raise WorkspaceProblem("The added search time is already exhausted. Choose a larger extension or start a new investigation.")
                    plan["budget"] = budget.metadata()
                    plan.setdefault("extensions", []).append({"additional_passes": additional_passes,
                        "additional_seconds": additional_passes * 180, "requested_at": now})
                    result["no_new_count"] = 0
                    result.pop("search_stop_reason", None)
                    result["budget"] = {**result.get("budget", {}), "effective": limits, "requested": limits, "stop_reason": "running"}
                result.pop("stop_reason", None)
                completed = len(result.get("passes", [])) + int(result.get("discarded_passes", 0))
                total = plan["budget"]["effective"]["passes"] + 2
                # The continuation synthesizes a new result; completed parent
                # rows and their conversation message targets remain unchanged.
                for key in ("summary", "answer", "coverage", "gaps"):
                    result.pop(key, None)
            else:
                plan, result, completed, total = {}, {}, 0, 0
            if current["state"] == "succeeded":
                parent_job_id = job_id
                job_id = f"research-job-{uuid.uuid4().hex}"
                plan["continued_from_job_id"] = parent_job_id
                plan["continuation_request"] = {"additional_passes": additional_passes, "expected_passes": expected_passes}
                self.connection.execute(
                    "INSERT INTO workbench_research_job(job_id,matter_id,actor_id,idempotency_key,"
                    "question,title,source_set_id,conversation_id,state,stage,message,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,'queued','queued','Investigation continued from checkpoint.',?,?)",
                    (job_id, matter_id, actor_id, continuation_key, current["question"], current["title"],
                     current["source_set_id"], conversation_id, now, now),
                )
            self.connection.execute(
                "UPDATE workbench_research_job SET state='queued',stage='queued',"
                "message='Investigation queued from checkpoint.',worker_id=NULL,cancellation_requested=0,"
                "plan_json=?,result_json=?,total_steps=?,completed_steps=?,"
                "candidate_count=?,evidence_count=?,result_message_id=NULL,started_at=NULL,finished_at=NULL,updated_at=? "
                "WHERE job_id=?", (json.dumps(plan), json.dumps(result), total, completed,
                                   result.get("full_text_synthesis_input", {}).get("counts", {}).get("candidate_findings", result.get("candidate_count", 0)),
                                   len(result.get("evidence", [])), now, job_id)
            )
            self._append_research_event_locked(
                job_id, state="queued", stage="queued", message="Investigation queued from checkpoint.",
                completed_steps=completed, total_steps=total, created_at=now,
            )
            row = self.connection.execute(
                "SELECT * FROM workbench_research_job WHERE job_id=?", (job_id,)
            ).fetchone()
        return self._research_job(row)

    def research_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._rows(
                "SELECT state,COUNT(*) AS count FROM workbench_research_job GROUP BY state"
            )
        counts = {state: 0 for state in ("queued", "running", "succeeded", "failed", "cancelled")}
        counts.update({row["state"]: int(row["count"]) for row in rows})
        return counts

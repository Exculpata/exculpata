"""Upload sessions, registered sources and ingestion jobs."""
from __future__ import annotations

import re
import sqlite3
import uuid
from datetime import timedelta
from typing import Mapping, Sequence

from ..source_locations import SourcePreflight
from ..store_records import (
    IngestJobRecord,
    IngestPlanItemRecord,
    IngestPlanRecord,
    UploadItemRecord,
    UploadSessionRecord,
    WorkspaceProblem,
)
from . import _SOURCE_COLLECTION

_UPLOAD_SESSION = re.compile(r"^upload-session-[0-9a-f]{32}$")
_UPLOAD_ITEM = re.compile(r"^upload-item-[0-9a-f]{32}$")


class IntakeStoreMixin:
    def create_ingest_plan(self, matter_id: str, preflight: SourcePreflight) -> IngestPlanRecord:
        """Persist the exact metadata-only set staff will confirm."""

        now = self._now()
        plan_id = f"ingest-plan-{uuid.uuid4().hex}"
        with self._lock, self.connection:
            if self._one(
                "SELECT 1 FROM workbench_matter m JOIN workbench_matter_lifecycle ml "
                "ON ml.matter_id=m.matter_id WHERE m.matter_id=? AND ml.state='active'",
                (matter_id,),
            ) is None:
                raise KeyError(matter_id)
            self.connection.execute(
                "INSERT INTO workbench_ingest_plan("
                "plan_id,matter_id,source_location_id,source_label,relative_folder,state,"
                "supported_count,unsupported_count,total_bytes,created_at,confirmed_at) "
                "VALUES (?,?,?,?,?,'review',?,?,?,?,NULL)",
                (
                    plan_id,
                    matter_id,
                    preflight.source_location_id,
                    preflight.label,
                    preflight.relative_folder,
                    len(preflight.supported),
                    preflight.unsupported_count,
                    preflight.total_bytes,
                    now,
                ),
            )
            self.connection.executemany(
                "INSERT INTO workbench_ingest_plan_item("
                "plan_id,ordinal,relative_path,display_name,media_type,byte_size,"
                "stable_device,stable_inode,stable_mtime_ns,document_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                [
                    (
                        plan_id,
                        ordinal,
                        item.relative_path,
                        item.display_name,
                        item.media_type,
                        item.byte_size,
                        item.stable_device,
                        item.stable_inode,
                        item.stable_mtime_ns,
                    )
                    for ordinal, item in enumerate(preflight.supported, 1)
                ],
            )
        return self.get_ingest_plan(matter_id, plan_id)

    def get_ingest_plan(self, matter_id: str, plan_id: str) -> IngestPlanRecord:
        if not re.fullmatch(r"ingest-plan-[0-9a-f]{32}", plan_id):
            raise KeyError(plan_id)
        row = self._one(
            "SELECT plan_id,matter_id,source_location_id,source_label,relative_folder,state,"
            "supported_count,unsupported_count,total_bytes,created_at,confirmed_at "
            "FROM workbench_ingest_plan WHERE plan_id=? AND matter_id=?",
            (plan_id, matter_id),
        )
        if row is None:
            raise KeyError(plan_id)
        return IngestPlanRecord(**row)

    def ingest_plan_items(self, matter_id: str, plan_id: str) -> tuple[IngestPlanItemRecord, ...]:
        self.get_ingest_plan(matter_id, plan_id)
        rows = self._rows(
            "SELECT plan_id,ordinal,relative_path,display_name,media_type,byte_size,"
            "stable_device,stable_inode,stable_mtime_ns,document_id "
            "FROM workbench_ingest_plan_item WHERE plan_id=? ORDER BY ordinal",
            (plan_id,),
        )
        return tuple(IngestPlanItemRecord(**row) for row in rows)

    def cancel_ingest_plan(self, matter_id: str, plan_id: str) -> None:
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_ingest_plan SET state='cancelled' "
                "WHERE plan_id=? AND matter_id=? AND state='review'",
                (plan_id, matter_id),
            ).rowcount
        if changed != 1:
            raise KeyError(plan_id)

    def confirm_ingest_plan(
        self,
        matter_id: str,
        plan_id: str,
        document_ids: Mapping[int, str],
        actor_id: str | None = None,
    ) -> tuple[IngestJobRecord, ...]:
        now = self._now()
        with self._immediate():
            plan = self._one(
                "SELECT ip.source_location_id,ip.source_label,ip.relative_folder,"
                "ip.state,ip.supported_count,m.owner_id "
                "FROM workbench_ingest_plan ip JOIN workbench_matter_lifecycle ml "
                "ON ml.matter_id=ip.matter_id JOIN workbench_matter m "
                "ON m.matter_id=ip.matter_id WHERE ip.plan_id=? AND ip.matter_id=? "
                "AND ml.state='active'",
                (plan_id, matter_id),
            )
            if plan is None or plan["state"] != "review":
                raise KeyError(plan_id)
            actor = actor_id or plan["owner_id"]
            self.membership(matter_id, actor)
            items = self._rows(
                "SELECT ordinal,relative_path FROM workbench_ingest_plan_item "
                "WHERE plan_id=? ORDER BY ordinal",
                (plan_id,),
            )
            expected = {int(item["ordinal"]) for item in items}
            if set(document_ids) != expected or len(expected) != int(plan["supported_count"]):
                raise ValueError("document mapping does not match the reviewed plan")
            collection_label = plan["source_label"]
            if plan["relative_folder"]:
                folder_label = str(plan["relative_folder"]).rstrip("/").rsplit("/", 1)[-1]
                collection_label = f"{collection_label} · {folder_label}"
            collection_label = collection_label[:160]
            collection = self._create_source_collection_locked(
                matter_id,
                collection_label,
                "registered",
                actor,
                now,
            )
            jobs: list[str] = []
            for item in items:
                ordinal = int(item["ordinal"])
                document_id = document_ids[ordinal]
                if not re.fullmatch(r"[0-9a-f]{32}", document_id):
                    raise ValueError("invalid document identifier")
                job_id = f"ingest-job-{uuid.uuid4().hex}"
                jobs.append(job_id)
                self.connection.execute(
                    "UPDATE workbench_ingest_plan_item SET document_id=? "
                    "WHERE plan_id=? AND ordinal=?",
                    (document_id, plan_id, ordinal),
                )
                self.connection.execute(
                    "INSERT INTO workbench_ingest_job("
                    "job_id,matter_id,document_id,plan_id,source_location_id,relative_path,"
                    "state,stage,created_at,updated_at) VALUES (?,?,?,?,?,?,'queued','Queued',?,?)",
                    (
                        job_id,
                        matter_id,
                        document_id,
                        plan_id,
                        plan["source_location_id"],
                        item["relative_path"],
                        now,
                        now,
                    ),
                )
                self._insert_organization_locked(
                    matter_id, document_id, collection.collection_id, item['relative_path'], actor, now,
                )
            self.connection.execute(
                "UPDATE workbench_ingest_plan SET state='confirmed',confirmed_at=? WHERE plan_id=?",
                (now, plan_id),
            )
            rows = self._rows(
                "SELECT * FROM workbench_ingest_job WHERE job_id IN ("
                + ",".join("?" for _ in jobs)
                + ") ORDER BY created_at,job_id",
                jobs,
            ) if jobs else []
        return tuple(IngestJobRecord(**row) for row in rows)

    def queue_upload(self, matter_id: str, document_id: str) -> IngestJobRecord:
        if not re.fullmatch(r"[0-9a-f]{32}", document_id):
            raise ValueError("invalid document identifier")
        job_id = f"ingest-job-{uuid.uuid4().hex}"
        now = self._now()
        with self._immediate():
            active = self._one(
                "SELECT 1 FROM workbench_matter_lifecycle "
                "WHERE matter_id=? AND state='active'",
                (matter_id,),
            )
            if active is None:
                raise KeyError(matter_id)
            self.connection.execute(
                "INSERT INTO workbench_ingest_job("
                "job_id,matter_id,document_id,state,stage,created_at,updated_at) "
                "VALUES (?,?,?,'queued','Queued',?,?)",
                (job_id, matter_id, document_id, now, now),
            )
            row = self._one("SELECT * FROM workbench_ingest_job WHERE job_id=?", (job_id,))
        return IngestJobRecord(**row)

    def recover_running_ingest_jobs(self) -> int:
        """Return interrupted work to the durable queue after process startup."""

        now = self._now()
        with self._lock, self.connection:
            return self.connection.execute(
                "UPDATE workbench_ingest_job SET state='queued',stage='Queued after restart',"
                "worker_id=NULL,started_at=NULL,updated_at=? WHERE state='running' AND matter_id IN (SELECT matter_id FROM workbench_matter_lifecycle WHERE state='active')",
                (now,),
            ).rowcount

    def _advance_matter_schedule_locked(
        self, queue_kind: str, matter_id: str
    ) -> None:
        if queue_kind not in {"ingest", "media", "media_summary"}:
            raise ValueError("invalid matter queue")
        next_sequence = int(
            self._one(
                "SELECT COALESCE(MAX(claim_sequence),0)+1 "
                "FROM workbench_job_matter_schedule WHERE queue_kind=?",
                (queue_kind,),
            )[0]
        )
        self.connection.execute(
            "INSERT INTO workbench_job_matter_schedule("
            "queue_kind,matter_id,claim_sequence) VALUES (?,?,?) "
            "ON CONFLICT(queue_kind,matter_id) DO UPDATE SET "
            "claim_sequence=excluded.claim_sequence",
            (queue_kind, matter_id, next_sequence),
        )

    def claim_ingest_job(self, worker_id: str) -> IngestJobRecord | None:
        worker = self._safe_text(worker_id, label="Worker identity", maximum=100)
        now = self._now()
        with self._lock, self.connection:
            row = self._one(
                "SELECT j.job_id,j.matter_id FROM workbench_ingest_job j "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=j.matter_id "
                "LEFT JOIN workbench_job_matter_schedule schedule "
                "ON schedule.queue_kind='ingest' AND schedule.matter_id=j.matter_id "
                "WHERE j.state='queued' AND ml.state='active' "
                "ORDER BY COALESCE(schedule.claim_sequence,0),j.created_at,j.job_id LIMIT 1"
            )
            if row is None:
                return None
            changed = self.connection.execute(
                "UPDATE workbench_ingest_job SET state='running',stage='Starting',"
                "attempts=attempts+1,worker_id=?,started_at=?,finished_at=NULL,updated_at=? "
                "WHERE job_id=? AND state='queued'",
                (worker, now, now, row["job_id"]),
            ).rowcount
            if changed != 1:
                return None
            self._advance_matter_schedule_locked("ingest", row["matter_id"])
            claimed = self._one("SELECT * FROM workbench_ingest_job WHERE job_id=?", (row["job_id"],))
        return IngestJobRecord(**claimed)

    def update_ingest_job(
        self,
        job_id: str,
        *,
        stage: str,
        completed_units: int = 0,
        total_units: int = 0,
        message: str = "",
    ) -> None:
        stage_value = self._safe_text(stage, label="Processing stage", maximum=80)
        message_value = self._safe_text(
            message, label="Processing message", maximum=240, required=False
        )
        if completed_units < 0 or total_units < 0 or (total_units and completed_units > total_units):
            raise ValueError("invalid processing progress")
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute(
                "UPDATE workbench_ingest_job SET stage=?,completed_units=?,total_units=?,"
                "message=?,updated_at=? WHERE job_id=? AND state='running'",
                (stage_value, completed_units, total_units, message_value, now, job_id),
            )

    def finish_ingest_job(self, job_id: str, *, succeeded: bool, message: str = "") -> None:
        value = self._safe_text(
            message, label="Processing message", maximum=240, required=False
        )
        state = "succeeded" if succeeded else "failed"
        stage = "Complete" if succeeded else "Needs attention"
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_ingest_job SET state=?,stage=?,message=?,worker_id=NULL,"
                "finished_at=?,updated_at=? WHERE job_id=? AND state='running'",
                (state, stage, value, now, now, job_id),
            ).rowcount
        if changed != 1:
            raise KeyError(job_id)

    def _ingest_job_row(self, matter_id, document_id) -> sqlite3.Row | None:
        return self._one("SELECT * FROM workbench_ingest_job WHERE matter_id=? AND document_id=?", (matter_id, document_id))

    def retry_ingest_job(self, matter_id: str, document_id: str) -> IngestJobRecord:
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_ingest_job SET state='queued',stage='Queued',message='',"
                "worker_id=NULL,started_at=NULL,finished_at=NULL,updated_at=? "
                "WHERE matter_id=? AND document_id=? AND state='failed' AND EXISTS ("
                "SELECT 1 FROM workbench_matter_lifecycle ml "
                "WHERE ml.matter_id=workbench_ingest_job.matter_id AND ml.state='active')",
                (now, matter_id, document_id),
            ).rowcount
            if changed != 1:
                raise KeyError(document_id)
            row = self._ingest_job_row(matter_id, document_id)
        return IngestJobRecord(**row)

    def cancel_document_ingest_job(self, matter_id: str, document_id: str) -> None:
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute(
                "UPDATE workbench_ingest_job SET state='cancelled',stage='Cancelled',"
                "worker_id=NULL,finished_at=?,updated_at=? "
                "WHERE matter_id=? AND document_id=? AND state IN ('queued','failed')",
                (now, now, matter_id, document_id),
            )

    def ingest_job(self, matter_id: str, document_id: str) -> IngestJobRecord | None:
        row = self._ingest_job_row(matter_id, document_id)
        return IngestJobRecord(**row) if row is not None else None

    def ingest_counts(self) -> dict[str, int]:
        return self._state_counts(
            "SELECT state,COUNT(*) FROM workbench_ingest_job GROUP BY state"
        )

    def create_upload_session(
        self,
        matter_id: str,
        actor_id: str,
        collection_name: str,
        files: Sequence[Mapping[str, object]],
        *,
        collection_id: str = "",
        intake_receipt_id: str = "",
        intake_ordinals: Sequence[int] = (),
    ) -> tuple[UploadSessionRecord, tuple[UploadItemRecord, ...]]:
        if not files:
            raise WorkspaceProblem("Choose at least one supported file.")
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        prepared: list[tuple[str, str, str, int]] = []
        seen: set[str] = set()
        total_bytes = 0
        for item in files:
            display_name = self._safe_text(
                str(item.get("display_name", "")), label="Source name", maximum=240
            )
            relative_path = self._safe_text(
                str(item.get("relative_path", "")),
                label="Source relative path",
                maximum=2_048,
            )
            media_type = self._safe_text(
                str(item.get("media_type", "")), label="Source type", maximum=120
            )
            size_value = item.get("expected_size")
            if isinstance(size_value, bool) or not isinstance(size_value, int) or size_value <= 0:
                raise WorkspaceProblem("Every selected source must have a valid size.")
            key = relative_path.casefold()
            if key in seen:
                raise WorkspaceProblem("The selected files contain the same relative path twice.")
            seen.add(key)
            total_bytes += size_value
            prepared.append((display_name, relative_path, media_type, size_value))
        now = self._now()
        with self._immediate():
            self.membership(matter_id, actor)
            if intake_receipt_id:
                receipts = self._intake_receipts()
                existing_session = receipts.validate_upload_locked(
                    matter_id, actor, intake_receipt_id, intake_ordinals, files
                )
                if existing_session:
                    return self.upload_session(matter_id, actor, existing_session)
            elif intake_ordinals:
                raise WorkspaceProblem("The upload receipt is missing. Review the selection again.")
            if collection_id:
                if not _SOURCE_COLLECTION.fullmatch(collection_id):
                    raise WorkspaceProblem("The upload collection is invalid.")
                collection_row = self._one(
                    "SELECT collection_id,kind,created_by FROM workbench_source_collection "
                    "WHERE matter_id=? AND collection_id=?",
                    (matter_id, collection_id),
                )
                if (
                    collection_row is None
                    or collection_row["kind"] != "upload"
                    or collection_row["created_by"] != actor
                ):
                    raise WorkspaceProblem(
                        "This upload collection cannot accept another batch."
                    )
                existing_paths = {
                    row[0].casefold()
                    for row in self._rows(
                        "SELECT i.relative_path FROM workbench_upload_item i "
                        "JOIN workbench_upload_session s "
                        "ON s.upload_session_id=i.upload_session_id "
                        "WHERE s.matter_id=? AND s.collection_id=? "
                        "AND i.state<>'cancelled'",
                        (matter_id, collection_id),
                    )
                }
                if existing_paths & seen:
                    raise WorkspaceProblem(
                        "The selected files repeat a relative path already in this upload collection."
                    )
                self.connection.execute(
                    "UPDATE workbench_source_collection SET updated_at=? "
                    "WHERE matter_id=? AND collection_id=?",
                    (now, matter_id, collection_id),
                )
                selected_collection_id = collection_id
            else:
                collection = self._create_source_collection_locked(
                    matter_id, collection_name, "upload", actor, now
                )
                selected_collection_id = collection.collection_id
            session_id = f"upload-session-{uuid.uuid4().hex}"
            self.connection.execute(
                "INSERT INTO workbench_upload_session("
                "upload_session_id,matter_id,collection_id,actor_id,state,item_count,"
                "total_bytes,created_at,updated_at) VALUES (?,?,?,?,'open',?,?,?,?)",
                (
                    session_id,
                    matter_id,
                    selected_collection_id,
                    actor,
                    len(prepared),
                    total_bytes,
                    now,
                    now,
                ),
            )
            item_ids: list[str] = []
            for ordinal, (display_name, relative_path, media_type, expected_size) in enumerate(
                prepared, 1
            ):
                item_id = f"upload-item-{uuid.uuid4().hex}"
                item_ids.append(item_id)
                self.connection.execute(
                    "INSERT INTO workbench_upload_item("
                    "upload_item_id,upload_session_id,matter_id,ordinal,display_name,"
                    "relative_path,media_type,expected_size,received_size,state,document_id,"
                    "message,updated_at) VALUES (?,?,?,?,?,?,?,?,0,'pending',NULL,'',?)",
                    (
                        item_id,
                        session_id,
                        matter_id,
                        ordinal,
                        display_name,
                        relative_path,
                        media_type,
                        expected_size,
                        now,
                    ),
                )
            if intake_receipt_id:
                receipts.bind_upload_locked(matter_id, intake_receipt_id, intake_ordinals, item_ids)
            return self.upload_session(matter_id, actor, session_id)

    def upload_session(
        self, matter_id: str, actor_id: str, session_id: str
    ) -> tuple[UploadSessionRecord, tuple[UploadItemRecord, ...]]:
        with self._lock:
            session = self.upload_session_record(matter_id, actor_id, session_id)
            items = self._rows(
                "SELECT upload_item_id,upload_session_id,matter_id,ordinal,display_name,"
                "relative_path,media_type,expected_size,received_size,state,document_id,"
                "message,updated_at FROM workbench_upload_item "
                "WHERE upload_session_id=? AND matter_id=? ORDER BY ordinal",
                (session_id, matter_id),
            )
        return session, tuple(UploadItemRecord(**item) for item in items)

    def upload_session_record(
        self, matter_id: str, actor_id: str, session_id: str
    ) -> UploadSessionRecord:
        """Return session metadata without materializing every upload item."""

        if not _UPLOAD_SESSION.fullmatch(session_id or ""):
            raise KeyError(session_id)
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        row = self._one(
            "SELECT upload_session_id,matter_id,collection_id,actor_id,state,item_count,"
            "total_bytes,created_at,updated_at FROM workbench_upload_session "
            "WHERE upload_session_id=? AND matter_id=? AND actor_id=?",
            (session_id, matter_id, actor),
        )
        if row is None:
            raise KeyError(session_id)
        return UploadSessionRecord(**row)

    def upload_session_summary(
        self, matter_id: str, actor_id: str, session_id: str
    ) -> Mapping[str, int | bool]:
        """Compute bounded upload/work counts in one database query."""

        session = self.upload_session_record(matter_id, actor_id, session_id)
        row = self._one(
            "WITH projected AS (SELECT i.received_size,i.state,i.media_type,"
            "CASE "
            "WHEN i.state IN ('failed','cancelled') THEN 'attention' "
            "WHEN i.document_id IS NULL THEN i.state "
            "WHEN c.source_state='ready' THEN 'ready' "
            "WHEN c.source_state='playback_only' THEN 'playback_only' "
            "WHEN c.source_state IN ('failed','needs_ocr','changed','missing','needs_review') "
            "THEN 'attention' "
            "WHEN mj.state IN ('succeeded','degraded') THEN 'ready' "
            "WHEN mj.state='failed' THEN 'attention' "
            "WHEN mj.state IN ('queued','running') THEN 'processing' "
            "WHEN ij.state='succeeded' THEN 'ready' "
            "WHEN ij.state='failed' THEN 'attention' "
            "WHEN ij.state IN ('queued','running') THEN 'processing' "
            "ELSE 'processing' END AS work_state "
            "FROM workbench_upload_item i "
            "LEFT JOIN workbench_source_catalog c ON c.matter_id=i.matter_id "
            "AND c.document_id=i.document_id "
            "LEFT JOIN workbench_ingest_job ij ON ij.matter_id=i.matter_id "
            "AND ij.document_id=i.document_id "
            "LEFT JOIN workbench_media_job mj ON mj.matter_id=i.matter_id "
            "AND mj.document_id=i.document_id AND mj.source_version_id=c.version_id "
            "WHERE i.matter_id=? AND i.upload_session_id=?) "
            "SELECT COUNT(*) AS item_count,COALESCE(SUM(received_size),0) AS received_bytes,"
            "COALESCE(SUM(state='queued'),0) AS queued_count,"
            "COALESCE(SUM(state IN ('failed','cancelled')),0) AS failed_count,"
            "COALESCE(SUM(work_state='processing'),0) AS processing_count,"
            "COALESCE(SUM(work_state='ready'),0) AS ready_count,"
            "COALESCE(SUM(work_state='playback_only'),0) AS playback_only_count,"
            "COALESCE(SUM(work_state='attention'),0) AS attention_count,"
            "COALESCE(SUM(media_type LIKE 'audio/%' OR media_type LIKE 'video/%'),0) "
            "AS media_count,"
            "COALESCE(SUM(state IN ('queued','failed','cancelled')),0) AS terminal_count "
            "FROM projected",
            (matter_id, session_id),
        )
        item_count = int(row["item_count"])
        processing_count = int(row["processing_count"])
        return {
            "received_bytes": int(row["received_bytes"]),
            "queued_count": int(row["queued_count"]),
            "failed_count": int(row["failed_count"]),
            "processing_count": processing_count,
            "ready_count": int(row["ready_count"]),
            "playback_only_count": int(row["playback_only_count"]),
            "attention_count": int(row["attention_count"]),
            "contains_media": bool(row["media_count"]),
            "review_ready": item_count > 0 and int(row["terminal_count"]) == item_count,
            "work_complete": processing_count == 0
            and session.state in {"complete", "partial"},
        }

    def recent_upload_sessions(
        self, matter_id: str, actor_id: str, *, limit: int = 5
    ) -> tuple[UploadSessionRecord, ...]:
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        bounded = min(max(int(limit), 1), 20)
        rows = self._rows(
            "SELECT upload_session_id,matter_id,collection_id,actor_id,state,item_count,"
            "total_bytes,created_at,updated_at FROM workbench_upload_session "
            "WHERE matter_id=? AND actor_id=? ORDER BY updated_at DESC LIMIT ?",
            (matter_id, actor, bounded),
        )
        return tuple(UploadSessionRecord(**row) for row in rows)

    def abandoned_upload_sessions(
        self, *, maximum_age_hours: int = 24
    ) -> tuple[UploadSessionRecord, ...]:
        if (
            isinstance(maximum_age_hours, bool)
            or not isinstance(maximum_age_hours, int)
            or not 1 <= maximum_age_hours <= 24 * 30
        ):
            raise ValueError("invalid abandoned upload age")
        cutoff = self._timestamp(
            self.current_time() - timedelta(hours=maximum_age_hours)
        )
        rows = self._rows(
            "SELECT s.upload_session_id,s.matter_id,s.collection_id,s.actor_id,"
            "s.state,s.item_count,s.total_bytes,s.created_at,s.updated_at "
            "FROM workbench_upload_session s "
            "JOIN workbench_matter_lifecycle ml ON ml.matter_id=s.matter_id "
            "WHERE ml.state='active' AND s.state='open' AND s.updated_at<=? "
            "AND EXISTS (SELECT 1 FROM workbench_upload_item i "
            "WHERE i.upload_session_id=s.upload_session_id "
            "AND i.state IN ('pending','uploading','uploaded')) "
            "ORDER BY s.updated_at,s.upload_session_id",
            (cutoff,),
        )
        return tuple(UploadSessionRecord(**row) for row in rows)

    def pending_upload_bytes(self, matter_id: str | None = None) -> int:
        """Return source bytes reserved but not yet present on managed storage."""

        where = "state IN ('pending','uploading','uploaded')"
        parameters: tuple[object, ...] = ()
        if matter_id is not None:
            where += " AND matter_id=?"
            parameters = (matter_id,)
        row = self._one(
            "SELECT COALESCE(SUM(expected_size-received_size),0) "
            f"FROM workbench_upload_item WHERE {where}",
            parameters,
        )
        return max(int(row[0]), 0)

    def upload_item(
        self, matter_id: str, actor_id: str, session_id: str, item_id: str
    ) -> UploadItemRecord:
        if not _UPLOAD_ITEM.fullmatch(item_id or ""):
            raise KeyError(item_id)
        self.upload_session_record(matter_id, actor_id, session_id)
        row = self._one(
            "SELECT upload_item_id,upload_session_id,matter_id,ordinal,display_name,"
            "relative_path,media_type,expected_size,received_size,state,document_id,"
            "message,updated_at FROM workbench_upload_item WHERE upload_item_id=? "
            "AND upload_session_id=? AND matter_id=?",
            (item_id, session_id, matter_id),
        )
        if row is None:
            raise KeyError(item_id)
        return UploadItemRecord(**row)

    def set_upload_item_offset(
        self,
        matter_id: str,
        actor_id: str,
        session_id: str,
        item_id: str,
        previous_size: int,
        received_size: int,
    ) -> UploadItemRecord:
        item = self.upload_item(matter_id, actor_id, session_id, item_id)
        if (
            previous_size != item.received_size
            or received_size < previous_size
            or received_size > item.expected_size
        ):
            raise WorkspaceProblem("The upload offset changed. Refresh its saved status and resume.")
        state = "uploaded" if received_size == item.expected_size else "uploading"
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_upload_item SET received_size=?,state=?,message='',updated_at=? "
                "WHERE upload_item_id=? AND upload_session_id=? AND matter_id=? "
                "AND received_size=? AND state IN ('pending','uploading','uploaded')",
                (received_size, state, now, item_id, session_id, matter_id, previous_size),
            ).rowcount
            if changed != 1:
                raise WorkspaceProblem("The upload state changed. Refresh its saved status and resume.")
            self.connection.execute(
                "UPDATE workbench_upload_session SET updated_at=? "
                "WHERE upload_session_id=? AND state='open'",
                (now, session_id),
            )
        return self.upload_item(matter_id, actor_id, session_id, item_id)

    def _update_upload_state_locked(self, session_id: str, now: str, *, failed: bool = False) -> None:
        row = self._one(
            "SELECT EXISTS(SELECT 1 FROM workbench_upload_item WHERE upload_session_id=? "
            "AND state IN ('pending','uploading','uploaded')) AS remaining, "
            "EXISTS(SELECT 1 FROM workbench_upload_item WHERE upload_session_id=? "
            "AND state IN ('failed','cancelled')) AS failures",
            (session_id, session_id),
        )
        terminal = "partial" if failed or row["failures"] else "complete"
        self.connection.execute(
            "UPDATE workbench_upload_session SET state=?,updated_at=? WHERE upload_session_id=?",
            ("open" if row["remaining"] else terminal, now, session_id),
        )

    def finish_upload_item(
        self,
        matter_id: str,
        actor_id: str,
        session_id: str,
        item_id: str,
        document_id: str,
        *,
        queue_ingestion: bool = True,
        source_version_id: str = "",
        media_details: Mapping[str, object] | None = None,
        maximum_media_bytes: int = 5 * 1024 * 1024 * 1024,
    ) -> tuple[UploadItemRecord, IngestJobRecord | None]:
        document = self._source_document_id(document_id)
        item = self.upload_item(matter_id, actor_id, session_id, item_id)
        if item.state == "queued":
            return item, self.ingest_job(matter_id, document)
        if item.state != "uploaded" or item.received_size != item.expected_size:
            raise WorkspaceProblem("Finish uploading this source before it is queued.")
        session = self.upload_session_record(matter_id, actor_id, session_id)
        now = self._now()
        job_id = f"ingest-job-{uuid.uuid4().hex}"
        media_values: tuple[str, str, int, str, int] | None = None
        if media_details is not None:
            if queue_ingestion:
                raise ValueError("media upload cannot enter document ingestion")
            version = self._safe_text(
                str(media_details.get("source_version_id") or ""),
                label="Source version",
                maximum=100,
            )
            digest = str(media_details.get("source_sha256") or "")
            size = int(media_details.get("byte_size") or 0)
            media_type = self._safe_text(
                str(media_details.get("media_type") or ""),
                label="Media type",
                maximum=100,
            )
            duration_ms = int(media_details.get("duration_ms") or 0)
            if (
                not re.fullmatch(r"[0-9a-f]{32}", version)
                or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or size != item.expected_size
                or not 0 < size <= int(maximum_media_bytes)
                or not 0 < duration_ms <= 12 * 60 * 60 * 1000
            ):
                raise ValueError("invalid media upload metadata")
            media_values = (version, digest, size, media_type, duration_ms)
        with self._lock, self.connection:
            linked_receipt = self._one(
                "SELECT source_version_id FROM workbench_intake_transfer WHERE matter_id=? AND upload_item_id=?",
                (matter_id, item_id),
            )
            if linked_receipt is not None:
                if not re.fullmatch(r"[0-9a-f]{32}", source_version_id):
                    raise WorkspaceProblem("The received source version is unavailable. Retry finalizing this upload.")
                if linked_receipt["source_version_id"] not in {"", source_version_id}:
                    raise WorkspaceProblem("The received source version changed. Review the upload again.")
                self.connection.execute(
                    "UPDATE workbench_intake_transfer SET source_version_id=? WHERE matter_id=? AND upload_item_id=?",
                    (source_version_id, matter_id, item_id),
                )
            self._insert_organization_locked(
                matter_id, document, session.collection_id, item.relative_path, actor_id, now, update_path=True,
            )
            if queue_ingestion:
                self.connection.execute(
                    "INSERT OR IGNORE INTO workbench_ingest_job("
                    "job_id,matter_id,document_id,state,stage,created_at,updated_at) "
                    "VALUES (?,?,?,'queued','Queued',?,?)",
                    (job_id, matter_id, document, now, now),
                )
            if media_values is not None:
                version, digest, size, media_type, duration_ms = media_values
                self.connection.execute(
                    "INSERT OR IGNORE INTO workbench_media_job("
                    "media_job_id,matter_id,document_id,source_version_id,requested_by,"
                    "source_sha256,byte_size,media_type,duration_ms,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        f"media-job-{uuid.uuid4().hex}",
                        matter_id,
                        document,
                        version,
                        actor_id,
                        digest,
                        size,
                        media_type,
                        duration_ms,
                        now,
                        now,
                    ),
                )
            self.connection.execute(
                "UPDATE workbench_upload_item SET state='queued',document_id=?,message='',"
                "updated_at=? WHERE upload_item_id=? AND upload_session_id=? "
                "AND matter_id=? AND state='uploaded'",
                (document, now, item_id, session_id, matter_id),
            )
            self._update_upload_state_locked(session_id, now)
            row = self._ingest_job_row(matter_id, document)
        return self.upload_item(matter_id, actor_id, session_id, item_id), (
            IngestJobRecord(**row) if row is not None else None
        )

    def fail_upload_item(
        self,
        matter_id: str,
        actor_id: str,
        session_id: str,
        item_id: str,
        message: str,
    ) -> UploadItemRecord:
        self.upload_item(matter_id, actor_id, session_id, item_id)
        value = self._safe_text(
            message, label="Upload message", maximum=240, required=False
        )
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute(
                "UPDATE workbench_upload_item SET state='failed',message=?,updated_at=? "
                "WHERE upload_item_id=? AND upload_session_id=? AND matter_id=? "
                "AND state NOT IN ('queued','cancelled')",
                (value, now, item_id, session_id, matter_id),
            )
            self._update_upload_state_locked(session_id, now, failed=True)
        return self.upload_item(matter_id, actor_id, session_id, item_id)

    def cancel_upload_session(
        self, matter_id: str, actor_id: str, session_id: str
    ) -> tuple[UploadItemRecord, ...]:
        session = self.upload_session_record(matter_id, actor_id, session_id)
        if session.state == "complete":
            raise WorkspaceProblem("That upload collection has already completed.")
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute(
                "UPDATE workbench_upload_item SET state='cancelled',"
                "message='Upload cancelled',updated_at=? WHERE upload_session_id=? "
                "AND matter_id=? AND state NOT IN ('queued','cancelled')",
                (now, session_id, matter_id),
            )
            self.connection.execute(
                "UPDATE workbench_upload_session SET state='cancelled',updated_at=? "
                "WHERE upload_session_id=? AND matter_id=?",
                (now, session_id, matter_id),
            )
        _, updated = self.upload_session(matter_id, actor_id, session_id)
        return tuple(item for item in updated if item.state == "cancelled")

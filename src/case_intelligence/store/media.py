"""Media operations using the caller’s workspace connection and lock."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Mapping, Sequence
from . import _MEDIA_CLIP
from ..external_model_grants import ModelDestination
from ..media_processor_errors import TranscriptionApprovalRequired
from ..store_records import (
    MediaClipRecord,
    MediaJobRecord,
    MediaSummaryRecord,
    MediaTranscriptRecord,
    SpeakerMappingRecord,
    TranscriptSegmentRecord,
    WorkspaceProblem,
)
from .constraints import (
    MAX_AUTOMATIC_MEDIA_SUMMARY_ATTEMPTS,
)


_TRANSCRIPT_SEGMENT = re.compile(r"^media-segment-[0-9a-f]{32}$")

_TRANSCRIPT = re.compile(r"^transcript-[0-9a-f]{32}$")

_MEDIA_JOB = re.compile(r"^media-job-[0-9a-f]{32}$")

class MediaStoreMixin:
    @staticmethod
    def _media_metadata_json(value: object, *, kind: str) -> str:
        expected = list if kind == "warnings" else dict
        if not isinstance(value, expected):
            raise ValueError(f"invalid media {kind}")
        try:
            encoded = json.dumps(
                value, ensure_ascii=True, separators=(",", ":"), sort_keys=True
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid media {kind}") from exc
        if len(encoded.encode("utf-8")) > 100_000:
            raise ValueError(f"media {kind} is too large")
        return encoded

    def queue_media_job(
        self,
        matter_id: str,
        document_id: str,
        source_version_id: str,
        actor_id: str,
        *,
        source_sha256: str,
        byte_size: int,
        media_type: str,
        duration_ms: int,
        maximum_byte_size: int = 5 * 1024 * 1024 * 1024,
    ) -> MediaJobRecord:
        document = self._source_document_id(document_id)
        version = self._safe_text(
            source_version_id, label="Source version", maximum=100
        )
        if not re.fullmatch(r"[0-9a-f]{32}", version):
            raise ValueError("invalid source version")
        if not re.fullmatch(r"[0-9a-f]{64}", source_sha256 or ""):
            raise ValueError("invalid source digest")
        if not 0 < byte_size <= int(maximum_byte_size):
            raise ValueError("invalid media size")
        if not 0 < duration_ms <= 12 * 60 * 60 * 1000:
            raise ValueError("invalid media duration")
        media = self._safe_text(media_type, label="Media type", maximum=100)
        self.membership(matter_id, actor_id)
        now = self._now()
        media_job_id = f"media-job-{uuid.uuid4().hex}"
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.membership(matter_id, actor_id)
            self.connection.execute(
                "INSERT INTO workbench_media_job("
                "media_job_id,matter_id,document_id,source_version_id,requested_by,"
                "source_sha256,byte_size,media_type,duration_ms,created_at,updated_at,dispatch_kind) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL)",
                (
                    media_job_id,
                    matter_id,
                    document,
                    version,
                    actor_id,
                    source_sha256,
                    byte_size,
                    media,
                    duration_ms,
                    now,
                    now,
                ),
            )
            row = self.connection.execute(
                "SELECT * FROM workbench_media_job WHERE media_job_id=?",
                (media_job_id,),
            ).fetchone()
        if row is None:
            raise RuntimeError("media job did not persist")
        return self._media_job(row)

    def recover_running_media_jobs(self) -> int:
        """Return interrupted connector work to one durable global queue."""

        now = self._now()
        with self._lock, self.connection:
            return self.connection.execute(
                "UPDATE workbench_media_job SET state='queued',"
                "stage='Resuming after restart',worker_id=NULL,updated_at=? "
                "WHERE state='running' AND matter_id IN (SELECT matter_id FROM workbench_matter_lifecycle WHERE state='active')",
                (now,),
            ).rowcount

    def claim_media_job(self, worker_id: str) -> MediaJobRecord | None:
        worker = self._safe_text(worker_id, label="Worker identity", maximum=100)
        now = self._now()
        with self._lock, self.connection:
            row = self.connection.execute(
                "SELECT job.media_job_id,job.matter_id FROM workbench_media_job job "
                "JOIN workbench_matter_lifecycle lifecycle "
                "ON lifecycle.matter_id=job.matter_id "
                "LEFT JOIN workbench_job_matter_schedule schedule "
                "ON schedule.queue_kind='media' AND schedule.matter_id=job.matter_id "
                "WHERE job.state='queued' AND lifecycle.state='active' "
                "ORDER BY COALESCE(schedule.claim_sequence,0),"
                "job.created_at,job.media_job_id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            changed = self.connection.execute(
                "UPDATE workbench_media_job SET state='running',stage='Starting',"
                "progress=0,attempts=attempts+1,worker_id=?,started_at=COALESCE(started_at,?),"
                "finished_at=NULL,message='',updated_at=? "
                "WHERE media_job_id=? AND state='queued'",
                (worker, now, now, row["media_job_id"]),
            ).rowcount
            if changed != 1:
                return None
            self._advance_matter_schedule_locked("media", row["matter_id"])
            claimed = self.connection.execute(
                "SELECT * FROM workbench_media_job WHERE media_job_id=?",
                (row["media_job_id"],),
            ).fetchone()
        return self._media_job(claimed) if claimed is not None else None

    def update_media_job(
        self,
        media_job_id: str,
        *,
        stage: str,
        progress: float,
        external_job_id: str | None = None,
        dispatch_kind: str | None = None,
        message: str = "",
    ) -> MediaJobRecord:
        if not _MEDIA_JOB.fullmatch(media_job_id or ""):
            raise ValueError("invalid media job")
        stage_value = self._safe_text(stage, label="Media stage", maximum=100)
        message_value = self._safe_text(
            message, label="Media message", maximum=240, required=False
        )
        if not isinstance(progress, (int, float)) or isinstance(progress, bool):
            raise ValueError("invalid media progress")
        progress_value = min(max(float(progress), 0.0), 1.0)
        external = None
        if external_job_id is not None:
            external = self._safe_text(
                external_job_id, label="Processor job", maximum=100
            )
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", external):
                raise ValueError("invalid processor job")
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_media_job SET stage=?,progress=?,"
                "external_job_id=COALESCE(?,external_job_id),dispatch_kind=COALESCE(?,dispatch_kind),message=?,updated_at=? "
                "WHERE media_job_id=? AND state='running'",
                (
                    stage_value,
                    progress_value,
                    external,
                    dispatch_kind,
                    message_value,
                    now,
                    media_job_id,
                ),
            ).rowcount
            row = self.connection.execute(
                "SELECT * FROM workbench_media_job WHERE media_job_id=?",
                (media_job_id,),
            ).fetchone()
        if changed != 1 or row is None:
            raise KeyError(media_job_id)
        return self._media_job(row)

    def save_media_preflight(
        self, media_job_id: str, result: Mapping[str, object], *, hold: bool, message: str
    ) -> MediaJobRecord:
        """Persist inspection before any submission; held ASR occupies no worker.

        The existing cancelled queue state means no transcription is scheduled.
        The bound preflight distinguishes playback-only/review from cancellation
        in staff views. No new schema or false transcript-success row is needed.
        """
        metadata = dict(result)
        metadata["inspection_id"] = uuid.uuid4().hex
        metadata["continued"] = False
        encoded = self._media_metadata_json({"preflight": metadata}, kind="quality")
        message = self._safe_text(message, label="Media message", maximum=240)
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_media_job SET quality_json=?,state=?,stage=?,message=?,"
                "worker_id=CASE WHEN ? THEN NULL ELSE worker_id END,updated_at=? "
                "WHERE media_job_id=? AND state='running' AND external_job_id IS NULL",
                (encoded, "cancelled" if hold else "running", "Recording checked",
                 message, int(hold), now, media_job_id),
            ).rowcount
            row = self.connection.execute(
                "SELECT * FROM workbench_media_job WHERE media_job_id=?", (media_job_id,)
            ).fetchone()
        if changed != 1 or row is None:
            raise KeyError(media_job_id)
        return self._media_job(row)

    def validate_media_preflight_decision(
        self, matter_id: str, document_id: str, source_version_id: str,
        actor_id: str, inspection_id: str, *, retry: bool
    ) -> MediaJobRecord:
        """Reject stale or inapplicable decisions before reading recording bytes."""
        with self._lock:
            self.membership(matter_id, actor_id)
            job = self.media_job(matter_id, document_id, source_version_id)
            if (job is None or job.state != "cancelled" or not inspection_id
                    or job.preflight.get("inspection_id") != inspection_id):
                raise KeyError(document_id)
            if not retry and job.preflight.get("outcome") in {"no_audio", "failed"}:
                raise ValueError("Check the recording again before transcription.")
            return job

    def decide_media_preflight(
        self, matter_id: str, document_id: str, source_version_id: str,
        actor_id: str, inspection_id: str, *, retry: bool, request_id: str,
        session_id: str | None = None
    ) -> MediaJobRecord:
        """Bind a version-bound review decision to its currently authorized actor."""
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            job = self.validate_media_preflight_decision(
                matter_id, document_id, source_version_id, actor_id, inspection_id, retry=retry
            )
            metadata = dict(job.preflight)
            metadata["continued"] = not retry
            encoded = self._media_metadata_json(
                {"preflight": metadata}, kind="quality"
            )
            changed = self.connection.execute(
                "UPDATE workbench_media_job SET state='queued',stage=?,message='',"
                "progress=0,quality_json=?,requested_by=?,dispatch_kind=NULL,started_at=NULL,finished_at=NULL,updated_at=? "
                "WHERE media_job_id=? AND state='cancelled'",
                ("Checking recording" if retry else "Queued for transcription",
                 encoded, actor_id, now, job.media_job_id),
            ).rowcount
            row = self.connection.execute(
                "SELECT * FROM workbench_media_job WHERE media_job_id=?", (job.media_job_id,)
            ).fetchone()
            if changed != 1 or row is None:
                raise KeyError(document_id)
            self._append_audit_event_locked(
                actor_principal_id=actor_id, session_id=session_id,
                matter_id=matter_id, request_id=request_id,
                action="media.preflight_retry" if retry else "media.preflight_continue",
                outcome="success", details={"state": "queued"},
            )
        return self._media_job(row)

    def finish_media_job(
        self,
        media_job_id: str,
        *,
        degraded: bool,
        message: str,
        warnings: Sequence[object] = (),
        quality: Mapping[str, object] | None = None,
        provenance: Mapping[str, object] | None = None,
    ) -> MediaJobRecord:
        state = "degraded" if degraded else "succeeded"
        warning_json = self._media_metadata_json(list(warnings), kind="warnings")
        quality_values = dict(quality or {})
        quality_values.pop("preflight", None)
        quality_json = self._media_metadata_json(quality_values, kind="quality")
        provenance_json = self._media_metadata_json(
            dict(provenance or {}), kind="provenance"
        )
        message_value = self._safe_text(
            message, label="Media message", maximum=240, required=False
        )
        now = self._now()
        with self._lock, self.connection:
            existing = self.connection.execute(
                "SELECT * FROM workbench_media_job WHERE media_job_id=?", (media_job_id,)
            ).fetchone()
            if existing is not None:
                preflight = self._media_job(existing).preflight
                if preflight:
                    quality_json = self._media_metadata_json(
                        {**quality_values, "preflight": dict(preflight)}, kind="quality"
                    )
            changed = self.connection.execute(
                "UPDATE workbench_media_job SET state=?,stage='Transcript ready',progress=1,"
                "worker_id=NULL,degraded=?,message=?,warnings_json=?,quality_json=?,"
                "provenance_json=?,finished_at=?,updated_at=? "
                "WHERE media_job_id=? AND state='running'",
                (
                    state,
                    int(degraded),
                    message_value,
                    warning_json,
                    quality_json,
                    provenance_json,
                    now,
                    now,
                    media_job_id,
                ),
            ).rowcount
            row = self.connection.execute(
                "SELECT * FROM workbench_media_job WHERE media_job_id=?",
                (media_job_id,),
            ).fetchone()
        if changed != 1 or row is None:
            raise KeyError(media_job_id)
        return self._media_job(row)

    def fail_media_job(self, media_job_id: str, message: str) -> MediaJobRecord:
        value = self._safe_text(
            message or "Transcription did not finish. Choose Try again.",
            label="Media message",
            maximum=240,
        )
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_media_job SET state='failed',stage='Needs attention',"
                "worker_id=NULL,message=?,finished_at=?,updated_at=? "
                "WHERE media_job_id=? AND state='running'",
                (value, now, now, media_job_id),
            ).rowcount
            row = self.connection.execute(
                "SELECT * FROM workbench_media_job WHERE media_job_id=?",
                (media_job_id,),
            ).fetchone()
        if changed != 1 or row is None:
            raise KeyError(media_job_id)
        return self._media_job(row)

    def retry_media_job(
        self, matter_id: str, document_id: str, actor_id: str
    ) -> MediaJobRecord:
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.membership(matter_id, actor_id)
            changed = self.connection.execute(
                "UPDATE workbench_media_job SET state='queued',stage='Queued',progress=0,"
                "external_job_id=CASE WHEN EXISTS (SELECT 1 FROM workbench_media_transcript t "
                "WHERE t.media_job_id=workbench_media_job.media_job_id) THEN external_job_id END,"
                "worker_id=NULL,message='',warnings_json='[]',"
                "quality_json='{}',provenance_json='{}',requested_by=?,started_at=NULL,finished_at=NULL,updated_at=? "
                "WHERE matter_id=? AND document_id=? AND state='failed'",
                (actor_id, now, matter_id, document_id),
            ).rowcount
            row = self.connection.execute(
                "SELECT * FROM workbench_media_job WHERE matter_id=? AND document_id=?",
                (matter_id, document_id),
            ).fetchone()
        if changed != 1 or row is None:
            raise KeyError(document_id)
        return self._media_job(row)

    def media_job(
        self, matter_id: str, document_id: str, source_version_id: str | None = None
    ) -> MediaJobRecord | None:
        query = "SELECT * FROM workbench_media_job WHERE matter_id=? AND document_id=?"
        parameters: tuple[object, ...] = (matter_id, document_id)
        if source_version_id is not None:
            query += " AND source_version_id=?"
            parameters += (source_version_id,)
        with self._lock:
            row = self.connection.execute(query, parameters).fetchone()
        return self._media_job(row) if row is not None else None

    def media_job_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._rows(
                "SELECT state,COUNT(*) AS count FROM workbench_media_job GROUP BY state"
            )
        counts = {
            state: 0
            for state in ("queued", "running", "succeeded", "degraded", "failed", "cancelled")
        }
        counts.update({str(row["state"]): int(row["count"]) for row in rows})
        return counts

    def media_jobs_for_matter(self, matter_id: str) -> tuple[MediaJobRecord, ...]:
        with self._lock:
            rows = self._rows(
                "SELECT * FROM workbench_media_job WHERE matter_id=? "
                "ORDER BY created_at,media_job_id",
                (matter_id,),
            )
        return tuple(self._media_job(row) for row in rows)

    def media_transcript(
        self, matter_id: str, document_id: str, source_version_id: str
    ) -> MediaTranscriptRecord | None:
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM workbench_media_transcript "
                "WHERE matter_id=? AND document_id=? AND source_version_id=?",
                (matter_id, document_id, source_version_id),
            ).fetchone()
        return self._media_transcript(row) if row is not None else None

    def import_media_transcript(
        self,
        media_job_id: str,
        *,
        segments: Sequence[Mapping[str, object]],
        degraded: bool = False,
        warnings: Sequence[object],
        quality: Mapping[str, object],
        provenance: Mapping[str, object],
        transcription_destination: ModelDestination | None = None,
    ) -> MediaTranscriptRecord:
        if not 0 < len(segments) <= 100_000:
            raise ValueError("transcript segment count is invalid")
        warning_json = self._media_metadata_json(list(warnings), kind="warnings")
        quality_json = self._media_metadata_json(dict(quality), kind="quality")
        provenance_json = self._media_metadata_json(dict(provenance), kind="provenance")
        with self._lock:
            job_row = self.connection.execute(
                "SELECT * FROM workbench_media_job WHERE media_job_id=?",
                (media_job_id,),
            ).fetchone()
        if job_row is None:
            raise KeyError(media_job_id)
        job = self._media_job(job_row)
        self.membership(job.matter_id, job.requested_by)
        existing = self.media_transcript(
            job.matter_id, job.document_id, job.source_version_id
        )
        if existing is not None:
            return existing
        if job.state != "running":
            raise WorkspaceProblem("This transcription job is not ready to import.")

        normalized: list[dict[str, object]] = []
        seen_external: set[str] = set()
        speakers: dict[str, str] = {}
        total_text = 0
        last_start = -1
        for ordinal, item in enumerate(segments, 1):
            if not isinstance(item, Mapping):
                raise ValueError("transcript segment is invalid")
            external = self._safe_text(
                str(item.get("external_segment_id") or ""),
                label="Processor segment",
                maximum=100,
            )
            if external in seen_external:
                raise ValueError("transcript segment identity is duplicated")
            seen_external.add(external)
            start_ms = int(item.get("start_ms", -1))
            end_ms = int(item.get("end_ms", -1))
            if (
                start_ms < 0
                or end_ms <= start_ms
                or end_ms > job.duration_ms + 2_000
                or start_ms < last_start
            ):
                raise ValueError("transcript timestamps are invalid")
            last_start = start_ms
            model_text = self._safe_text(
                str(item.get("model_text") or ""),
                label="Transcript text",
                maximum=20_000,
                multiline=True,
            )
            total_text += len(model_text)
            if total_text > 20_000_000:
                raise ValueError("transcript text is too large")
            translated_value = item.get("translated_text")
            translated = None
            if translated_value:
                translated = self._safe_text(
                    str(translated_value),
                    label="Translated transcript text",
                    maximum=20_000,
                    multiline=True,
                )
            cluster = self._safe_text(
                str(item.get("speaker_cluster") or "UNKNOWN"),
                label="Speaker cluster",
                maximum=100,
            )
            display = self._safe_text(
                str(item.get("speaker_display_name") or cluster),
                label="Speaker label",
                maximum=120,
            )
            speakers.setdefault(cluster, display)
            confidence_value = item.get("confidence")
            confidence = None
            if confidence_value is not None:
                confidence = float(confidence_value)
                if not 0 <= confidence <= 1:
                    raise ValueError("transcript confidence is invalid")
            normalized.append(
                {
                    "ordinal": ordinal,
                    "external_segment_id": external,
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "speaker_cluster": cluster,
                    "model_text": model_text,
                    "translated_text": translated,
                    "confidence": confidence,
                    "low_confidence": int(bool(item.get("low_confidence"))),
                    "overlap": int(bool(item.get("overlap"))),
                }
            )
        digest_payload = json.dumps(
            normalized, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        transcript_digest = hashlib.sha256(digest_payload).hexdigest()
        now = self._now()
        transcript_id = f"transcript-{uuid.uuid4().hex}"
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.membership(job.matter_id, job.requested_by)
            current = self.connection.execute(
                "SELECT 1 FROM workbench_media_job WHERE media_job_id=? AND state='running' "
                "AND attempts=? AND worker_id IS ? AND requested_by=? "
                "AND dispatch_kind IS ? AND external_job_id IS ?",
                (media_job_id, job.attempts, job.worker_id, job.requested_by,
                 job.dispatch_kind, job.external_job_id),
            ).fetchone()
            if current is None:
                raise WorkspaceProblem("This transcription job changed before import.")
            if job.dispatch_kind == "api" and (
                not isinstance(transcription_destination, ModelDestination)
                or transcription_destination.capability != "transcription"
                or not self._model_grant_allows_locked(job.matter_id, transcription_destination)
            ):
                # Preserve any observed destination rotation and its grant-expiration audit.
                self.connection.commit()
                raise TranscriptionApprovalRequired()
            self.connection.execute(
                "UPDATE workbench_media_job SET degraded=? WHERE media_job_id=?",
                (int(degraded), media_job_id),
            )
            self.connection.execute(
                "INSERT INTO workbench_media_transcript("
                "transcript_id,matter_id,document_id,source_version_id,media_job_id,"
                "duration_ms,segment_count,transcript_digest,warnings_json,quality_json,"
                "provenance_json,imported_by,imported_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    transcript_id,
                    job.matter_id,
                    job.document_id,
                    job.source_version_id,
                    job.media_job_id,
                    job.duration_ms,
                    len(normalized),
                    transcript_digest,
                    warning_json,
                    quality_json,
                    provenance_json,
                    job.requested_by,
                    now,
                    now,
                ),
            )
            for item in normalized:
                self.connection.execute(
                    "INSERT INTO workbench_transcript_segment("
                    "segment_id,transcript_id,matter_id,ordinal,external_segment_id,start_ms,"
                    "end_ms,speaker_cluster,model_text,translated_text,confidence,low_confidence,"
                    "overlap,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        f"media-segment-{uuid.uuid4().hex}",
                        transcript_id,
                        job.matter_id,
                        item["ordinal"],
                        item["external_segment_id"],
                        item["start_ms"],
                        item["end_ms"],
                        item["speaker_cluster"],
                        item["model_text"],
                        item["translated_text"],
                        item["confidence"],
                        item["low_confidence"],
                        item["overlap"],
                        now,
                    ),
                )
            for cluster, display in sorted(speakers.items()):
                self.connection.execute(
                    "INSERT INTO workbench_speaker_mapping_revision("
                    "mapping_revision_id,transcript_id,matter_id,speaker_cluster,revision,"
                    "display_name,identity_state,edited_by,edited_at) "
                    "VALUES (?,?,?,?,0,?,'cluster',?,?)",
                    (
                        f"speaker-mapping-{uuid.uuid4().hex}",
                        transcript_id,
                        job.matter_id,
                        cluster,
                        display,
                        job.requested_by,
                        now,
                    ),
                )
            self.connection.execute(
                "INSERT INTO workbench_media_summary("
                "transcript_id,matter_id,document_id,source_version_id,"
                "total_segment_count,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                (
                    transcript_id,
                    job.matter_id,
                    job.document_id,
                    job.source_version_id,
                    len(normalized),
                    now,
                    now,
                ),
            )
            row = self.connection.execute(
                "SELECT * FROM workbench_media_transcript WHERE transcript_id=?",
                (transcript_id,),
            ).fetchone()
        if row is None:
            raise RuntimeError("transcript did not persist")
        return self._media_transcript(row)

    def media_summary(
        self, matter_id: str, document_id: str, source_version_id: str
    ) -> MediaSummaryRecord | None:
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM workbench_media_summary WHERE matter_id=? "
                "AND document_id=? AND source_version_id=?",
                (matter_id, document_id, source_version_id),
            ).fetchone()
        return self._media_summary(row) if row is not None else None

    def ensure_media_summary_queue(self) -> int:
        """Queue missing overviews and bounded startup recovery for failures.

        This is intentionally idempotent and content-free.  It is run when the
        media coordinator starts so transcripts created before the overview
        feature, or committed immediately before an interrupted process exit,
        receive the same durable automatic treatment as new transcripts. A
        failed automatic overview receives at most two restart retries (three
        total attempts); staff can still explicitly retry after that bound.
        """

        now = self._now()
        with self._lock, self.connection:
            inserted = self.connection.execute(
                "INSERT INTO workbench_media_summary("
                "transcript_id,matter_id,document_id,source_version_id,"
                "total_segment_count,created_at,updated_at) "
                "SELECT transcript.transcript_id,transcript.matter_id,"
                "transcript.document_id,transcript.source_version_id,"
                "transcript.segment_count,?,? "
                "FROM workbench_media_transcript transcript "
                "JOIN workbench_matter_lifecycle lifecycle "
                "ON lifecycle.matter_id=transcript.matter_id "
                "LEFT JOIN workbench_media_summary summary "
                "ON summary.transcript_id=transcript.transcript_id "
                "WHERE lifecycle.state='active' AND summary.transcript_id IS NULL",
                (now, now),
            ).rowcount
            retried = self.connection.execute(
                "UPDATE workbench_media_summary SET state='queued',payload_json='{}',"
                "basis_digest='',covered_segment_count=0,"
                "message='Retrying the automatic overview after restart.',"
                "started_at=NULL,finished_at=NULL,updated_at=? "
                "WHERE state='failed' AND attempts<? AND EXISTS ("
                "SELECT 1 FROM workbench_matter_lifecycle lifecycle "
                "WHERE lifecycle.matter_id=workbench_media_summary.matter_id "
                "AND lifecycle.state='active')",
                (now, MAX_AUTOMATIC_MEDIA_SUMMARY_ATTEMPTS),
            ).rowcount
        return int(inserted) + int(retried)

    def claim_media_summary(self) -> MediaSummaryRecord | None:
        """Claim the oldest new or stale overview from active matter state."""

        now = self._now()
        with self._lock, self.connection:
            row = self.connection.execute(
                "SELECT summary.transcript_id,summary.matter_id "
                "FROM workbench_media_summary summary "
                "JOIN workbench_matter_lifecycle lifecycle "
                "ON lifecycle.matter_id=summary.matter_id "
                "LEFT JOIN workbench_job_matter_schedule schedule "
                "ON schedule.queue_kind='media_summary' "
                "AND schedule.matter_id=summary.matter_id "
                "WHERE summary.state IN ('queued','stale') "
                "AND lifecycle.state='active' "
                "ORDER BY COALESCE(schedule.claim_sequence,0),"
                "CASE WHEN summary.state='queued' THEN summary.created_at "
                "ELSE summary.updated_at END,summary.transcript_id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            changed = self.connection.execute(
                "UPDATE workbench_media_summary SET state='running',"
                "attempts=attempts+1,payload_json='{}',basis_digest='',"
                "covered_segment_count=0,"
                "message='Creating an orientation from the machine transcript.',"
                "started_at=?,finished_at=NULL,updated_at=? "
                "WHERE transcript_id=? AND state IN ('queued','stale')",
                (now, now, row["transcript_id"]),
            ).rowcount
            if changed != 1:
                return None
            self._advance_matter_schedule_locked(
                "media_summary", row["matter_id"]
            )
            claimed = self.connection.execute(
                "SELECT * FROM workbench_media_summary WHERE transcript_id=?",
                (row["transcript_id"],),
            ).fetchone()
        return self._media_summary(claimed) if claimed is not None else None

    def media_summary_counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._rows(
                "SELECT state,COUNT(*) AS count FROM workbench_media_summary GROUP BY state"
            )
        counts = {state: 0 for state in ("queued", "running", "ready", "stale", "failed")}
        counts.update({str(row["state"]): int(row["count"]) for row in rows})
        return counts

    def media_summaries_for_matter(
        self, matter_id: str
    ) -> tuple[MediaSummaryRecord, ...]:
        with self._lock:
            rows = self._rows(
                "SELECT * FROM workbench_media_summary WHERE matter_id=? "
                "ORDER BY updated_at,transcript_id",
                (matter_id,),
            )
        return tuple(self._media_summary(row) for row in rows)

    def recover_running_media_summaries(self) -> int:
        now = self._now()
        with self._lock, self.connection:
            return self.connection.execute(
                "UPDATE workbench_media_summary SET "
                "state=CASE WHEN attempts>=? THEN 'failed' ELSE 'queued' END,"
                "message=CASE WHEN attempts>=? "
                "THEN 'The automatic overview recovery limit was reached.' "
                "ELSE 'Resuming overview after restart.' END,updated_at=? "
                "WHERE state='running' AND matter_id IN (SELECT matter_id FROM workbench_matter_lifecycle WHERE state='active')",
                (
                    MAX_AUTOMATIC_MEDIA_SUMMARY_ATTEMPTS,
                    MAX_AUTOMATIC_MEDIA_SUMMARY_ATTEMPTS,
                    now,
                ),
            ).rowcount

    def start_media_summary(self, transcript_id: str) -> MediaSummaryRecord:
        if not _TRANSCRIPT.fullmatch(transcript_id or ""):
            raise KeyError(transcript_id)
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_media_summary SET state='running',attempts=attempts+1,"
                "message='Creating an orientation from the machine transcript.',"
                "started_at=COALESCE(started_at,?),finished_at=NULL,updated_at=? "
                "WHERE transcript_id=? AND state='queued'",
                (now, now, transcript_id),
            ).rowcount
            row = self.connection.execute(
                "SELECT * FROM workbench_media_summary WHERE transcript_id=?",
                (transcript_id,),
            ).fetchone()
        if changed != 1 or row is None:
            raise KeyError(transcript_id)
        return self._media_summary(row)

    def finish_media_summary(
        self,
        transcript_id: str,
        *,
        payload: Mapping[str, object],
        basis_digest: str,
        covered_segment_count: int,
        total_segment_count: int,
    ) -> MediaSummaryRecord:
        if not _TRANSCRIPT.fullmatch(transcript_id or ""):
            raise KeyError(transcript_id)
        if not re.fullmatch(r"[0-9a-f]{64}", basis_digest or ""):
            raise ValueError("invalid media summary basis")
        if not 0 <= covered_segment_count <= total_segment_count <= 100_000:
            raise ValueError("invalid media summary coverage")
        payload_json = self._media_metadata_json(dict(payload), kind="summary")
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_media_summary SET state='ready',payload_json=?,"
                "basis_digest=?,covered_segment_count=?,total_segment_count=?,"
                "message='',finished_at=?,updated_at=? "
                "WHERE transcript_id=? AND state='running'",
                (
                    payload_json,
                    basis_digest,
                    covered_segment_count,
                    total_segment_count,
                    now,
                    now,
                    transcript_id,
                ),
            ).rowcount
            row = self.connection.execute(
                "SELECT * FROM workbench_media_summary WHERE transcript_id=?",
                (transcript_id,),
            ).fetchone()
        if changed != 1 or row is None:
            raise KeyError(transcript_id)
        return self._media_summary(row)

    def fail_media_summary(self, transcript_id: str, message: str) -> MediaSummaryRecord:
        if not _TRANSCRIPT.fullmatch(transcript_id or ""):
            raise KeyError(transcript_id)
        value = self._safe_text(
            message or "The transcript overview could not be created. Try again.",
            label="Media summary message",
            maximum=240,
        )
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_media_summary SET state='failed',message=?,"
                "finished_at=?,updated_at=? WHERE transcript_id=? AND state='running'",
                (value, now, now, transcript_id),
            ).rowcount
            row = self.connection.execute(
                "SELECT * FROM workbench_media_summary WHERE transcript_id=?",
                (transcript_id,),
            ).fetchone()
        if changed != 1 or row is None:
            raise KeyError(transcript_id)
        return self._media_summary(row)

    def queue_media_summary(
        self, matter_id: str, document_id: str, source_version_id: str, actor_id: str
    ) -> MediaSummaryRecord:
        self.membership(matter_id, actor_id)
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.membership(matter_id, actor_id)
            transcript = self.connection.execute(
                "SELECT transcript_id,segment_count FROM workbench_media_transcript "
                "WHERE matter_id=? AND document_id=? AND source_version_id=?",
                (matter_id, document_id, source_version_id),
            ).fetchone()
            if transcript is None:
                raise KeyError(document_id)
            existing = self.connection.execute(
                "SELECT state FROM workbench_media_summary WHERE transcript_id=?",
                (transcript["transcript_id"],),
            ).fetchone()
            if existing is None:
                self.connection.execute(
                    "INSERT INTO workbench_media_summary("
                    "transcript_id,matter_id,document_id,source_version_id,"
                    "total_segment_count,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                    (
                        transcript["transcript_id"],
                        matter_id,
                        document_id,
                        source_version_id,
                        int(transcript["segment_count"]),
                        now,
                        now,
                    ),
                )
            elif existing["state"] in {"failed", "stale"}:
                self.connection.execute(
                    "UPDATE workbench_media_summary SET state='queued',payload_json='{}',"
                    "basis_digest='',covered_segment_count=0,message='',"
                    "started_at=NULL,finished_at=NULL,updated_at=? WHERE transcript_id=?",
                    (now, transcript["transcript_id"]),
                )
            else:
                raise WorkspaceProblem("This transcript overview is already current or in progress.")
            row = self.connection.execute(
                "SELECT * FROM workbench_media_summary WHERE transcript_id=?",
                (transcript["transcript_id"],),
            ).fetchone()
        if row is None:
            raise RuntimeError("media summary did not persist")
        return self._media_summary(row)

    def transcript_segments(
        self,
        matter_id: str,
        document_id: str,
        source_version_id: str,
    ) -> tuple[TranscriptSegmentRecord, ...]:
        with self._lock:
            rows = self._rows(
                "WITH text_revision AS ("
                " SELECT revision.segment_id,revision.text,revision.revision "
                " FROM workbench_transcript_segment_revision revision "
                " JOIN (SELECT segment_id,MAX(revision) AS revision "
                "       FROM workbench_transcript_segment_revision GROUP BY segment_id) latest "
                " ON latest.segment_id=revision.segment_id AND latest.revision=revision.revision"
                "), speaker_revision AS ("
                " SELECT mapping.transcript_id,mapping.speaker_cluster,mapping.display_name,"
                "        mapping.identity_state,mapping.revision "
                " FROM workbench_speaker_mapping_revision mapping "
                " JOIN (SELECT transcript_id,speaker_cluster,MAX(revision) AS revision "
                "       FROM workbench_speaker_mapping_revision "
                "       GROUP BY transcript_id,speaker_cluster) latest "
                " ON latest.transcript_id=mapping.transcript_id "
                " AND latest.speaker_cluster=mapping.speaker_cluster "
                " AND latest.revision=mapping.revision"
                ") SELECT segment.segment_id,segment.transcript_id,segment.matter_id,"
                "segment.ordinal,segment.external_segment_id,segment.start_ms,segment.end_ms,"
                "segment.speaker_cluster,segment.model_text,segment.translated_text,"
                "segment.confidence,segment.low_confidence,segment.overlap,"
                "COALESCE(text_revision.text,segment.model_text) AS current_text,"
                "COALESCE(text_revision.revision,0) AS current_revision,"
                "speaker_revision.display_name AS speaker_display_name,"
                "speaker_revision.identity_state AS speaker_identity_state,"
                "speaker_revision.revision AS speaker_revision,segment.created_at "
                "FROM workbench_transcript_segment segment "
                "JOIN workbench_media_transcript transcript "
                "ON transcript.transcript_id=segment.transcript_id "
                "LEFT JOIN text_revision ON text_revision.segment_id=segment.segment_id "
                "JOIN speaker_revision ON speaker_revision.transcript_id=segment.transcript_id "
                "AND speaker_revision.speaker_cluster=segment.speaker_cluster "
                "WHERE transcript.matter_id=? AND transcript.document_id=? "
                "AND transcript.source_version_id=? ORDER BY segment.ordinal",
                (matter_id, document_id, source_version_id),
            )
        return tuple(self._transcript_segment(row) for row in rows)

    def transcript_speakers(
        self, matter_id: str, document_id: str, source_version_id: str
    ) -> tuple[SpeakerMappingRecord, ...]:
        with self._lock:
            rows = self._rows(
                "WITH latest AS ("
                " SELECT mapping.transcript_id,mapping.speaker_cluster,MAX(mapping.revision) revision "
                " FROM workbench_speaker_mapping_revision mapping "
                " GROUP BY mapping.transcript_id,mapping.speaker_cluster"
                ") SELECT mapping.transcript_id,mapping.matter_id,mapping.speaker_cluster,"
                "mapping.display_name,mapping.identity_state,mapping.revision,"
                "COUNT(segment.segment_id) AS segment_count,mapping.edited_by,mapping.edited_at "
                "FROM workbench_speaker_mapping_revision mapping "
                "JOIN latest ON latest.transcript_id=mapping.transcript_id "
                "AND latest.speaker_cluster=mapping.speaker_cluster "
                "AND latest.revision=mapping.revision "
                "JOIN workbench_media_transcript transcript "
                "ON transcript.transcript_id=mapping.transcript_id "
                "LEFT JOIN workbench_transcript_segment segment "
                "ON segment.transcript_id=mapping.transcript_id "
                "AND segment.speaker_cluster=mapping.speaker_cluster "
                "WHERE transcript.matter_id=? AND transcript.document_id=? "
                "AND transcript.source_version_id=? "
                "GROUP BY mapping.mapping_revision_id "
                "ORDER BY mapping.speaker_cluster",
                (matter_id, document_id, source_version_id),
            )
        return tuple(self._speaker_mapping(row) for row in rows)

    def transcript_support_history(
        self,
        matter_id: str,
        document_id: str,
        source_version_id: str,
    ) -> dict[int, tuple[str, ...]]:
        """Return actual prior transcript excerpts for legacy citation lookup.

        Text and speaker-label revisions are merged in their saved order, so
        lookup remains linear in real edits rather than generating combinations
        that never appeared in the reviewed transcript.
        """

        with self._lock:
            segments = self._rows(
                "SELECT segment.segment_id,segment.ordinal,segment.speaker_cluster,"
                "segment.model_text FROM workbench_transcript_segment segment "
                "JOIN workbench_media_transcript transcript "
                "ON transcript.transcript_id=segment.transcript_id "
                "WHERE transcript.matter_id=? AND transcript.document_id=? "
                "AND transcript.source_version_id=? ORDER BY segment.ordinal",
                (matter_id, document_id, source_version_id),
            )
            text_rows = self._rows(
                "SELECT revision.segment_id,revision.revision,revision.text,revision.edited_at "
                "FROM workbench_transcript_segment_revision revision "
                "JOIN workbench_transcript_segment segment "
                "ON segment.segment_id=revision.segment_id "
                "JOIN workbench_media_transcript transcript "
                "ON transcript.transcript_id=segment.transcript_id "
                "WHERE transcript.matter_id=? AND transcript.document_id=? "
                "AND transcript.source_version_id=? "
                "ORDER BY revision.edited_at,revision.revision",
                (matter_id, document_id, source_version_id),
            )
            speaker_rows = self._rows(
                "SELECT mapping.speaker_cluster,mapping.revision,mapping.display_name,"
                "mapping.edited_at FROM workbench_speaker_mapping_revision mapping "
                "JOIN workbench_media_transcript transcript "
                "ON transcript.transcript_id=mapping.transcript_id "
                "WHERE transcript.matter_id=? AND transcript.document_id=? "
                "AND transcript.source_version_id=? "
                "ORDER BY mapping.edited_at,mapping.revision",
                (matter_id, document_id, source_version_id),
            )
        text_events: dict[str, list[tuple[str, int, str]]] = {}
        for row in text_rows:
            text_events.setdefault(str(row["segment_id"]), []).append(
                (str(row["edited_at"]), int(row["revision"]), str(row["text"]))
            )
        speaker_initial: dict[str, str] = {}
        speaker_events: dict[str, list[tuple[str, int, str]]] = {}
        for row in speaker_rows:
            cluster = str(row["speaker_cluster"])
            revision = int(row["revision"])
            if revision == 0:
                speaker_initial[cluster] = str(row["display_name"])
            else:
                speaker_events.setdefault(cluster, []).append(
                    (str(row["edited_at"]), revision, str(row["display_name"]))
                )
        staff_initial = {
            cluster: f"Speaker {ordinal}"
            for ordinal, cluster in enumerate(sorted(speaker_initial), 1)
        }
        history: dict[int, tuple[str, ...]] = {}
        for row in segments:
            segment_id = str(row["segment_id"])
            cluster = str(row["speaker_cluster"])
            text = str(row["model_text"])
            labels = {
                speaker_initial.get(cluster, cluster),
                staff_initial.get(cluster, cluster),
            }
            excerpts = [f"{label}: {text}" for label in sorted(labels)]
            events = [
                (when, revision, "text", value)
                for when, revision, value in text_events.get(segment_id, ())
            ] + [
                (when, revision, "speaker", value)
                for when, revision, value in speaker_events.get(cluster, ())
            ]
            for _when, _revision, kind, value in sorted(events):
                if kind == "text":
                    text = value
                else:
                    labels = {value}
                for label in sorted(labels):
                    excerpt = f"{label}: {text}"
                    if excerpt not in excerpts:
                        excerpts.append(excerpt)
            history[int(row["ordinal"])] = tuple(excerpts)
        return history

    def revise_transcript_segment(
        self,
        matter_id: str,
        document_id: str,
        source_version_id: str,
        segment_id: str,
        *,
        expected_revision: int,
        text: str,
        actor_id: str,
    ) -> TranscriptSegmentRecord:
        if not _TRANSCRIPT_SEGMENT.fullmatch(segment_id or ""):
            raise KeyError(segment_id)
        value = self._safe_text(
            text, label="Transcript text", maximum=20_000, multiline=True
        )
        now = self._now()
        with self._member_write(matter_id, actor_id) as editor:
            row = self.connection.execute(
                "SELECT segment.segment_id,segment.model_text,transcript.transcript_id "
                "FROM workbench_transcript_segment segment "
                "JOIN workbench_media_transcript transcript "
                "ON transcript.transcript_id=segment.transcript_id "
                "WHERE segment.segment_id=? AND transcript.matter_id=? "
                "AND transcript.document_id=? AND transcript.source_version_id=?",
                (segment_id, matter_id, document_id, source_version_id),
            ).fetchone()
            if row is None:
                raise KeyError(segment_id)
            revision_row = self.connection.execute(
                "SELECT revision,text FROM workbench_transcript_segment_revision "
                "WHERE segment_id=? ORDER BY revision DESC LIMIT 1",
                (segment_id,),
            ).fetchone()
            current_revision = int(revision_row["revision"]) if revision_row else 0
            current_text = str(revision_row["text"]) if revision_row else str(row["model_text"])
            if expected_revision != current_revision:
                raise WorkspaceProblem(
                    "This transcript passage changed in another session. Refresh before editing it."
                )
            if value != current_text:
                self.connection.execute(
                    "INSERT INTO workbench_transcript_segment_revision("
                    "revision_id,segment_id,matter_id,revision,text,edited_by,edited_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (
                        f"segment-revision-{uuid.uuid4().hex}",
                        segment_id,
                        matter_id,
                        current_revision + 1,
                        value,
                        editor,
                        now,
                    ),
                )
                self.connection.execute(
                    "UPDATE workbench_media_transcript SET review_state='human_reviewed',"
                    "updated_at=? WHERE transcript_id=?",
                    (now, row["transcript_id"]),
                )
                self.connection.execute(
                    "UPDATE workbench_media_summary SET state='stale',"
                    "message='The transcript changed after this overview was created.',"
                    "updated_at=? WHERE transcript_id=? AND state IN ('queued','running','ready')",
                    (now, row["transcript_id"]),
                )
            return next(
                segment for segment in self.transcript_segments(matter_id, document_id, source_version_id)
                if segment.segment_id == segment_id
            )

    def revise_speaker_mapping(
        self,
        matter_id: str,
        document_id: str,
        source_version_id: str,
        speaker_cluster: str,
        *,
        expected_revision: int,
        display_name: str,
        identity_state: str,
        actor_id: str,
    ) -> SpeakerMappingRecord:
        cluster = self._safe_text(
            speaker_cluster, label="Speaker cluster", maximum=100
        )
        if identity_state not in {"cluster", "confirmed"}:
            raise WorkspaceProblem("Speaker review state is invalid.")
        label = self._safe_text(
            display_name, label="Speaker label", maximum=120
        )
        now = self._now()
        with self._member_write(matter_id, actor_id) as editor:
            row = self.connection.execute(
                "SELECT mapping.transcript_id,mapping.revision,mapping.display_name,"
                "mapping.identity_state FROM workbench_speaker_mapping_revision mapping "
                "JOIN workbench_media_transcript transcript "
                "ON transcript.transcript_id=mapping.transcript_id "
                "WHERE transcript.matter_id=? AND transcript.document_id=? "
                "AND transcript.source_version_id=? AND mapping.speaker_cluster=? "
                "ORDER BY mapping.revision DESC LIMIT 1",
                (matter_id, document_id, source_version_id, cluster),
            ).fetchone()
            if row is None:
                raise KeyError(cluster)
            revision = int(row["revision"])
            if expected_revision != revision:
                raise WorkspaceProblem(
                    "This speaker label changed in another session. Refresh before editing it."
                )
            if label != row["display_name"] or identity_state != row["identity_state"]:
                self.connection.execute(
                    "INSERT INTO workbench_speaker_mapping_revision("
                    "mapping_revision_id,transcript_id,matter_id,speaker_cluster,revision,"
                    "display_name,identity_state,edited_by,edited_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        f"speaker-mapping-{uuid.uuid4().hex}",
                        row["transcript_id"],
                        matter_id,
                        cluster,
                        revision + 1,
                        label,
                        identity_state,
                        editor,
                        now,
                    ),
                )
                self.connection.execute(
                    "UPDATE workbench_media_transcript SET review_state='human_reviewed',"
                    "updated_at=? WHERE transcript_id=?",
                    (now, row["transcript_id"]),
                )
                self.connection.execute(
                    "UPDATE workbench_media_summary SET state='stale',"
                    "message='Speaker labels changed after this overview was created.',"
                    "updated_at=? WHERE transcript_id=? AND state IN ('queued','running','ready')",
                    (now, row["transcript_id"]),
                )
            return next(
                speaker for speaker in self.transcript_speakers(matter_id, document_id, source_version_id)
                if speaker.speaker_cluster == cluster
            )

    def create_media_clip(
        self,
        matter_id: str,
        document_id: str,
        source_version_id: str,
        *,
        title: str,
        start_ms: int,
        end_ms: int,
        actor_id: str,
    ) -> MediaClipRecord:
        label = self._safe_text(title, label="Clip title", maximum=160)
        clip_id = f"media-clip-{uuid.uuid4().hex}"
        now = self._now()
        with self._member_write(matter_id, actor_id) as creator:
            transcript = self.media_transcript(matter_id, document_id, source_version_id)
            if transcript is None:
                raise KeyError(document_id)
            if (start_ms < 0 or end_ms > transcript.duration_ms
                    or not 1_000 <= end_ms - start_ms <= 10 * 60 * 1000):
                raise WorkspaceProblem(
                    "Choose a clip between one second and ten minutes within this recording."
                )
            self.connection.execute(
                "INSERT INTO workbench_media_clip("
                "clip_id,matter_id,document_id,source_version_id,title,start_ms,end_ms,"
                "created_by,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    clip_id,
                    matter_id,
                    document_id,
                    source_version_id,
                    label,
                    start_ms,
                    end_ms,
                    creator,
                    now,
                ),
            )
            row = self.connection.execute(
                "SELECT * FROM workbench_media_clip WHERE clip_id=?", (clip_id,)
            ).fetchone()
        if row is None:
            raise RuntimeError("media clip did not persist")
        return self._media_clip(row)

    def media_clips(
        self, matter_id: str, document_id: str, source_version_id: str
    ) -> tuple[MediaClipRecord, ...]:
        with self._lock:
            rows = self._rows(
                "SELECT * FROM workbench_media_clip WHERE matter_id=? AND document_id=? "
                "AND source_version_id=? ORDER BY start_ms,created_at,clip_id",
                (matter_id, document_id, source_version_id),
            )
        return tuple(self._media_clip(row) for row in rows)

    def media_clip(self, matter_id: str, clip_id: str) -> MediaClipRecord:
        if not _MEDIA_CLIP.fullmatch(clip_id or ""):
            raise KeyError(clip_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM workbench_media_clip WHERE matter_id=? AND clip_id=?",
                (matter_id, clip_id),
            ).fetchone()
        if row is None:
            raise KeyError(clip_id)
        return self._media_clip(row)

    def delete_media_clip(self, matter_id: str, clip_id: str, actor_id: str) -> None:
        with self._member_write(matter_id, actor_id):
            changed = self.connection.execute(
                "DELETE FROM workbench_media_clip WHERE matter_id=? AND clip_id=?",
                (matter_id, clip_id),
            ).rowcount
        if changed != 1:
            raise KeyError(clip_id)

    def remove_media_document(self, matter_id: str, document_id: str) -> str | None:
        """Remove durable derived media state and return transient job id to purge."""

        with self._lock, self.connection:
            row = self.connection.execute(
                "SELECT external_job_id FROM workbench_media_job "
                "WHERE matter_id=? AND document_id=?",
                (matter_id, document_id),
            ).fetchone()
            self.connection.execute(
                "DELETE FROM workbench_media_job WHERE matter_id=? AND document_id=?",
                (matter_id, document_id),
            )
        return str(row["external_job_id"]) if row and row["external_job_id"] else None

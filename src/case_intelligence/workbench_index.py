"""Rebuild derived indexes, project media, and refresh or remove a source under its guard."""
from __future__ import annotations

import logging
from typing import Sequence
from .generation import EvidenceItem, GenerationRejected
from .media_evidence import TranscriptSummaryResult, transcript_summary_basis, transcript_summary_windows
from . import transcript_search
from .container_evidence import ARCHIVE_MEDIA_TYPES
from .upload_contracts import UploadProblem
from .pilot_records import PilotDocument
from .pilot_uploads import PilotStore
from .retrieval_endpoints import EndpointFailure, RetrievalGrantRequired
from .retrieval_input import INPUT_BLOCKED_STAGE, RetrievalInputProblem
from .postgres_retrieval import (
    delete_postgres_document, retain_postgres_workbench_matters, upsert_postgres_document,
)
from .store_records import MatterRecord, TranscriptSegmentRecord


class SourceIndex:
    def _rebuild_all_indexes(self) -> None:
        """Incrementally reconcile derived search rows without a startup rebuild."""

        matters = self.workspace.all_matters()
        postgres_reconciliation_ready = bool(
            self.postgres_ready and self.postgres_connection is not None
        )
        if postgres_reconciliation_ready:
            try:
                retain_postgres_workbench_matters(
                    self.postgres_connection,
                    matter_ids=tuple(row[0] for row in self.workspace.connection.execute(
                        "SELECT matter_id FROM workbench_matter_lifecycle WHERE state<>'deleted'")),
                )
            except Exception:
                try:
                    self.postgres_connection.rollback()
                except Exception as rollback_exc:
                    logging.getLogger(__name__).debug("PostgreSQL matter-retention rollback failed (%s)", type(rollback_exc).__name__)
                self.postgres_ready = False
                self.learned_retrieval = False
                postgres_reconciliation_ready = False
        for matter in matters:
            store = self.source_store(matter)
            transcript_search.reconcile_transcripts(self, matter, store)
            if postgres_reconciliation_ready:
                try:
                    with self.postgres_connection.cursor() as cursor:
                        cursor.execute(
                            "SELECT document_id,current_source_version_id FROM review_document "
                            "WHERE matter_id=%s",
                            (matter.matter_id,),
                        )
                        indexed = {row[0]: row[1] for row in cursor}
                    ready = {item.document_id: item for item in store.ready_documents()}
                    for document_id in indexed.keys() - ready.keys():
                        delete_postgres_document(
                            self.postgres_connection,
                            matter_id=matter.matter_id,
                            document_id=document_id,
                        )
                    for document in ready.values():
                        if indexed.get(document.document_id) != document.version_id:
                            self._index_document(matter, document)
                except Exception:
                    try:
                        self.postgres_connection.rollback()
                    except Exception as rollback_exc:
                        logging.getLogger(__name__).debug("PostgreSQL document-reconciliation rollback failed (%s)", type(rollback_exc).__name__)
                    self.postgres_ready = False
                    self.learned_retrieval = False
                    postgres_reconciliation_ready = False

    def _index_document(self, matter: MatterRecord, document: PilotDocument) -> None:
        if document.media_type in ARCHIVE_MEDIA_TYPES.values():
            return
        if not self.postgres_ready or self.postgres_connection is None:
            return
        units = document.parsed_units()

        def project(embedder):
            upsert_postgres_document(
                self.postgres_connection,
                matter_id=matter.matter_id,
                matter_name=matter.display_name,
                document_id=document.document_id,
                display_name=document.display_name,
                media_type=document.media_type,
                units=units,
                embedder=embedder,
                source_version_id=document.version_id,
                content_digest=document.digest,
                byte_size=document.size,
                storage_key=(
                    document.stored_name
                    if document.origin == "upload"
                    else f"registered:{document.source_location_id}:{document.relative_path}"
                ),
                ensure_schema=False,
            )

        with self._postgres_lock:
            embedder = self._matter_embedding(matter.matter_id)
            try:
                project(embedder)
            except RetrievalGrantRequired:
                embedder = None
                project(None)
            except EndpointFailure as exc:
                self._retrieval_endpoint_failed("EMBEDDING", str(exc))
                embedder = None
                project(None)
            if units:
                self._record_embedding_projection(embedder is not None)

    def _project_media_transcript(
        self,
        matter: MatterRecord,
        document: PilotDocument,
        segments: Sequence[TranscriptSegmentRecord],
        degraded: bool,
    ) -> None:
        transcript_search.project_transcript(self, matter, document, degraded)

    def _summarize_media_transcript(
        self,
        document: PilotDocument,
        segments: Sequence[TranscriptSegmentRecord],
    ) -> TranscriptSummaryResult:
        windows = transcript_summary_windows(segments)
        if not windows:
            raise GenerationRejected("The transcript does not contain summary material.")
        packet = tuple(
            EvidenceItem(
                window.evidence_id,
                document.display_name,
                window.location,
                window.excerpt,
                "transcript",
                document_id=document.document_id,
            )
            for window in windows
        )
        answer = self.generator.answer(
            (
                "Create a concise orientation overview of what this machine transcript "
                "appears to say. Identify major topics, requests, decisions, disagreements, "
                "and next steps only when they are present. Do not state that an underlying "
                "event occurred, and do not infer speaker identity or relationships."
            ),
            packet,
        )
        if not answer.answerable or not answer.claims:
            raise GenerationRejected("The transcript overview did not contain supported points.")
        window_map = {window.evidence_id: window for window in windows}
        claims: list[dict[str, object]] = []
        for claim in answer.claims:
            citations = [
                {
                    "location": window_map[identifier].location,
                    "start_ms": window_map[identifier].start_ms,
                    "end_ms": window_map[identifier].end_ms,
                    "ordinal": window_map[identifier].first_ordinal,
                }
                for identifier in claim.evidence_ids
                if identifier in window_map
            ]
            if citations:
                claims.append({"text": claim.text, "citations": citations})
        if not claims:
            raise GenerationRejected("The transcript overview did not retain citations.")
        covered = sum(window.segment_count for window in windows)
        total = len(segments)
        return TranscriptSummaryResult(
            payload={
                "kind": "media-transcript-overview",
                "introduction": "Orientation from the machine transcript",
                "evidence_notice": answer.evidence_notice.replace(
                    "this answer reports", "this overview reports"
                ),
                "claims": claims,
                "coverage": {
                    "mode": "full" if covered == total else "representative",
                    "covered_segment_count": covered,
                    "total_segment_count": total,
                },
            },
            basis_digest=transcript_summary_basis(segments),
            covered_segment_count=covered,
            total_segment_count=total,
        )

    def refresh_media_projection(self, matter: MatterRecord, document: PilotDocument) -> bool:
        return transcript_search.refresh_projection(self, matter, document)

    def index_document(self, matter: MatterRecord, document_id: str) -> None:
        store = self.source_store(matter)
        document = store.get(document_id)
        if document.state != "ready" or not self.postgres_ready:
            return
        try:
            self._index_document(matter, document)
        except Exception as exc:
            if self.postgres_connection is not None:
                with self._postgres_lock:
                    self.postgres_connection.rollback()
            document.state = "failed"
            document.message = str(exc) if isinstance(exc, RetrievalInputProblem) else "Saved, but processing did not finish. Choose Try again."
            if isinstance(exc, RetrievalInputProblem):
                document.processing_stage = INPUT_BLOCKED_STAGE
            store._save()

    def retry_document(
        self, matter: MatterRecord, token: str, actor_id: str | None = None
    ) -> None:
        store = self.source_store(matter)
        with store.mutation_guard():
            return self._retry_document_locked(matter, token, actor_id, store)

    def _retry_document_locked(
        self,
        matter: MatterRecord,
        token: str,
        actor_id: str | None,
        store: PilotStore,
    ) -> None:
        document = store.get_by_action_token(token)
        if document.processing_stage == INPUT_BLOCKED_STAGE:
            raise UploadProblem(document.message, 409)
        media_job = self.workspace.media_job(
            matter.matter_id, document.document_id, document.version_id
        )
        if media_job is not None:
            if media_job.state != "failed":
                raise UploadProblem("This source cannot be retried right now.", 409)
            document.state = "queued"
            document.message = "Queued for transcription"
            document.processing_stage = "Queued for transcription"
            document.completed_units = 0
            document.total_units = 0
            store._save()
            self.workspace.retry_media_job(
                matter.matter_id,
                document.document_id,
                actor_id or media_job.requested_by,
            )
            if self.media is not None:
                self.media.notify()
            if self.playback is not None and document.has_video:
                self.playback.ensure(
                    matter,
                    document,
                    retry=document.playback_state == "failed",
                )
            return
        job = self.workspace.ingest_job(matter.matter_id, document.document_id)
        if job is not None:
            if job.state != "failed":
                raise UploadProblem("This source cannot be retried right now.", 409)
            document.state = "queued"
            document.message = "Queued for processing"
            document.processing_stage = "Queued"
            store._save()
            self.workspace.retry_ingest_job(matter.matter_id, document.document_id)
            if self.ingestion is not None:
                self.ingestion.notify()
            return
        document = store.retry(document.document_id)
        self.index_document(matter, document.document_id)

    def remove_document(self, matter: MatterRecord, token: str) -> None:
        store = self.source_store(matter)
        with store.mutation_guard():
            self._remove_document_locked(matter, token, store)

    def _remove_document_locked(
        self, matter: MatterRecord, token: str, store: PilotStore
    ) -> None:
        document = store.get_by_action_token(token)
        media_job = self.workspace.media_job(
            matter.matter_id, document.document_id, document.version_id
        )
        if media_job is not None and media_job.state == "running":
            raise UploadProblem("This source is being processed and cannot be removed yet.", 409)
        media_summary = self.workspace.media_summary(
            matter.matter_id, document.document_id, document.version_id
        )
        if media_summary is not None and media_summary.state == "running":
            raise UploadProblem(
                "This transcript overview is still being created. Try removing the source again shortly.",
                409,
            )
        job = self.workspace.ingest_job(matter.matter_id, document.document_id)
        if job is not None and job.state == "running":
            raise UploadProblem("This source is being processed and cannot be removed yet.", 409)
        if media_job is not None and (
            self.media is None or not self.media.cancel_external(media_job)
        ):
            raise UploadProblem(
                "Temporary transcription files could not be removed yet. Try removing this source again shortly.",
                409,
            )
        if self.playback is not None and not self.playback.cancel_document(
            matter.matter_id, document.document_id
        ):
            raise UploadProblem(
                "This video is still preparing browser playback. Try removing it again shortly.",
                409,
            )
        if job is not None:
            self.workspace.cancel_document_ingest_job(matter.matter_id, document.document_id)
        if self.postgres_connection is not None and self.postgres_ready:
            with self._postgres_lock:
                delete_postgres_document(
                    self.postgres_connection,
                    matter_id=matter.matter_id,
                    document_id=document.document_id,
                )
        if media_job is not None:
            self.workspace.remove_media_document(
                matter.matter_id, document.document_id
            )
        store.remove(document.document_id)
        self.workspace.remove_source_organization(
            matter.matter_id, document.document_id
        )

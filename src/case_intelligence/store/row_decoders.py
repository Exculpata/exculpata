"""Validate stored fields and decode SQLite rows into immutable workspace records."""
from __future__ import annotations

import json
import sqlite3
import unicodedata
from ..derived_text import presentation_text
from ..store_records import (
    AnalysisRunRecord, AnswerEventRecord, AnswerJobRecord, AuditEventRecord,
    ConversationOrganizationRecord, ConversationRecord, IngestJobRecord, IngestPlanItemRecord,
    IngestPlanRecord, MatterActivityRecord, MatterLifecycleRecord, MatterMembershipRecord, MatterRecord,
    MatterRetentionRecord, MediaClipRecord, MediaJobRecord, MediaSummaryRecord, MediaTranscriptRecord,
    PrincipalPreferenceRecord, PrincipalRecord, ResearchEventRecord, ResearchJobRecord,
    ReviewCriterionRecord, ReviewCriterionVersionRecord, ReviewDecisionRecord, ReviewFindingRecord,
    ReviewFindingReferenceRecord, ReviewRunRecord, SessionRecord, SourceCatalogRecord,
    SourceCollectionRecord, SourceOrganizationRecord, SourceSetRecord, SpeakerMappingRecord,
    TranscriptSegmentRecord, UploadItemRecord, UploadSessionRecord, WorkspaceProblem,
)


class RecordDecoderMixin:
    @staticmethod
    def _safe_text(
        value: str,
        *,
        label: str,
        maximum: int,
        required: bool = True,
        multiline: bool = False,
    ) -> str:
        prepared = (value or "").replace("\r\n", "\n").replace("\r", "\n")
        normalized = unicodedata.normalize("NFC", prepared).strip()
        if required and not normalized:
            raise WorkspaceProblem(f"{label} is required.")
        if len(normalized) > maximum:
            raise WorkspaceProblem(f"{label} is too long.")
        if any(
            unicodedata.category(character) in {"Cc", "Cf"}
            and not (multiline and character in {"\n", "\t"})
            for character in normalized
        ):
            raise WorkspaceProblem(f"{label} contains unsupported characters.")
        return normalized

    @staticmethod
    def _derived_text(
        value: str, *, label: str, maximum: int, required: bool = True,
        multiline: bool = False,
    ) -> str:
        """Bound prose before projecting controls; never use for source identity."""
        value = value or ""
        if len(value) > maximum:
            raise WorkspaceProblem(f"{label} is too long. Shorten the text and save again; existing work is retained.")
        prepared = presentation_text(value).replace("\r\n", "\n").replace("\r", "\n")
        normalized = unicodedata.normalize("NFC", prepared).strip()
        if not multiline:
            normalized = normalized.replace("\n", " ").replace("\t", " ")
        if required and not normalized:
            raise WorkspaceProblem(f"{label} is required. Add readable text and save again; existing work is retained.")
        if len(normalized) > maximum:
            raise WorkspaceProblem(f"{label} is too long.")
        return normalized

    @staticmethod
    def _source_text(
        value: str, *, label: str, maximum: int, required: bool = True,
        multiline: bool = True,
    ) -> str:
        """Keep bounded citation snapshots exact, including controls and NFC basis."""
        value = value or ""
        if len(value) > maximum:
            raise WorkspaceProblem(f"{label} is too long. Open the original source and save a shorter supported passage.")
        if required and not value.strip():
            raise WorkspaceProblem(f"{label} is required.")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise WorkspaceProblem(f"{label} contains invalid Unicode. Open the original source for review; existing work is retained.") from exc
        return value

    @staticmethod
    def _matter(row: sqlite3.Row) -> MatterRecord:
        return MatterRecord(**dict(row))

    @staticmethod
    def _principal(row: sqlite3.Row) -> PrincipalRecord:
        return PrincipalRecord(**dict(row))

    @staticmethod
    def _lifecycle(row: sqlite3.Row) -> MatterLifecycleRecord:
        return MatterLifecycleRecord(**dict(row))

    @staticmethod
    def _retention(row: sqlite3.Row) -> MatterRetentionRecord:
        return MatterRetentionRecord(**dict(row))

    @staticmethod
    def _preference(row: sqlite3.Row) -> PrincipalPreferenceRecord:
        return PrincipalPreferenceRecord(**dict(row))

    @staticmethod
    def _session(row: sqlite3.Row) -> SessionRecord:
        return SessionRecord(**dict(row))

    @staticmethod
    def _membership(row: sqlite3.Row) -> MatterMembershipRecord:
        return MatterMembershipRecord(**dict(row))

    @staticmethod
    def _audit_event(row: sqlite3.Row) -> AuditEventRecord:
        values = dict(row)
        try:
            details = json.loads(values.pop("details_json"))
        except (json.JSONDecodeError, TypeError) as exc:
            raise RuntimeError("stored audit metadata is invalid") from exc
        if not isinstance(details, dict):
            raise RuntimeError("stored audit metadata is invalid")
        return AuditEventRecord(details=details, **values)

    @staticmethod
    def _conversation(row: sqlite3.Row) -> ConversationRecord:
        return ConversationRecord(**dict(row))

    @staticmethod
    def _conversation_organization(
        row: sqlite3.Row,
    ) -> ConversationOrganizationRecord:
        return ConversationOrganizationRecord(**dict(row))

    @staticmethod
    def _plan(row: sqlite3.Row) -> IngestPlanRecord:
        return IngestPlanRecord(**dict(row))

    @staticmethod
    def _plan_item(row: sqlite3.Row) -> IngestPlanItemRecord:
        return IngestPlanItemRecord(**dict(row))

    @staticmethod
    def _job(row: sqlite3.Row) -> IngestJobRecord:
        return IngestJobRecord(**dict(row))

    @staticmethod
    def _decoded_json(value: object, expected: type, label: str):
        try:
            decoded = json.loads(str(value))
        except (json.JSONDecodeError, TypeError) as exc:
            raise RuntimeError(f"stored {label} metadata is invalid") from exc
        if not isinstance(decoded, expected):
            raise RuntimeError(f"stored {label} metadata is invalid")
        return decoded

    @classmethod
    def _media_job(cls, row: sqlite3.Row) -> MediaJobRecord:
        values = dict(row)
        values["progress"] = float(values["progress"])
        values["degraded"] = int(values["degraded"])
        values["warnings"] = tuple(
            cls._decoded_json(values.pop("warnings_json"), list, "media warning")
        )
        values["quality"] = cls._decoded_json(
            values.pop("quality_json"), dict, "media quality"
        )
        values["provenance"] = cls._decoded_json(
            values.pop("provenance_json"), dict, "media provenance"
        )
        return MediaJobRecord(**values)

    @classmethod
    def _media_transcript(cls, row: sqlite3.Row) -> MediaTranscriptRecord:
        values = dict(row)
        values["warnings"] = tuple(
            cls._decoded_json(values.pop("warnings_json"), list, "transcript warning")
        )
        values["quality"] = cls._decoded_json(
            values.pop("quality_json"), dict, "transcript quality"
        )
        values["provenance"] = cls._decoded_json(
            values.pop("provenance_json"), dict, "transcript provenance"
        )
        return MediaTranscriptRecord(**values)

    @classmethod
    def _media_summary(cls, row: sqlite3.Row) -> MediaSummaryRecord:
        values = dict(row)
        values["attempts"] = int(values["attempts"])
        values["covered_segment_count"] = int(values["covered_segment_count"])
        values["total_segment_count"] = int(values["total_segment_count"])
        values["payload"] = cls._decoded_json(
            values.pop("payload_json"), dict, "media summary"
        )
        return MediaSummaryRecord(**values)

    @staticmethod
    def _transcript_segment(row: sqlite3.Row) -> TranscriptSegmentRecord:
        values = dict(row)
        values["ordinal"] = int(values["ordinal"])
        values["start_ms"] = int(values["start_ms"])
        values["end_ms"] = int(values["end_ms"])
        values["current_revision"] = int(values["current_revision"])
        values["speaker_revision"] = int(values["speaker_revision"])
        values["low_confidence"] = int(values["low_confidence"])
        values["overlap"] = int(values["overlap"])
        if values["confidence"] is not None:
            values["confidence"] = float(values["confidence"])
        return TranscriptSegmentRecord(**values)

    @staticmethod
    def _speaker_mapping(row: sqlite3.Row) -> SpeakerMappingRecord:
        values = dict(row)
        values["revision"] = int(values["revision"])
        values["segment_count"] = int(values["segment_count"])
        return SpeakerMappingRecord(**values)

    @staticmethod
    def _media_clip(row: sqlite3.Row) -> MediaClipRecord:
        values = dict(row)
        values["start_ms"] = int(values["start_ms"])
        values["end_ms"] = int(values["end_ms"])
        return MediaClipRecord(**values)

    @staticmethod
    def _source_collection(row: sqlite3.Row) -> SourceCollectionRecord:
        values = dict(row)
        values.pop("name_key", None)
        values["source_count"] = int(values.get("source_count", 0))
        return SourceCollectionRecord(**values)

    @staticmethod
    def _source_organization(row: sqlite3.Row) -> SourceOrganizationRecord:
        return SourceOrganizationRecord(**dict(row))

    @staticmethod
    def _source_catalog(row: sqlite3.Row) -> SourceCatalogRecord:
        values = dict(row)
        values.pop("display_name_key", None)
        values.pop("search_key", None)
        values.pop("cataloged_at", None)
        values.pop("updated_at", None)
        for name in (
            "completed_units",
            "total_units",
            "page_count",
            "duration_ms",
            "byte_size",
            "retryable",
            "removable",
            "has_video",
        ):
            values[name] = int(values[name])
        return SourceCatalogRecord(**values)

    @staticmethod
    def _source_set(row: sqlite3.Row) -> SourceSetRecord:
        values = dict(row)
        values.pop("name_key", None)
        values["source_count"] = int(values.get("source_count", 0))
        return SourceSetRecord(**values)

    @staticmethod
    def _upload_session(row: sqlite3.Row) -> UploadSessionRecord:
        return UploadSessionRecord(**dict(row))

    @staticmethod
    def _upload_item(row: sqlite3.Row) -> UploadItemRecord:
        return UploadItemRecord(**dict(row))

    @staticmethod
    def _answer_job(row: sqlite3.Row) -> AnswerJobRecord:
        return AnswerJobRecord(**dict(row))

    @staticmethod
    def _answer_event(row: sqlite3.Row) -> AnswerEventRecord:
        return AnswerEventRecord(**dict(row))

    @staticmethod
    def _research_job(row: sqlite3.Row) -> ResearchJobRecord:
        values = dict(row)
        values["plan"] = json.loads(values.pop("plan_json") or "{}")
        values["result"] = json.loads(values.pop("result_json") or "{}")
        for name in (
            "attempts", "cancellation_requested", "total_steps", "completed_steps",
            "candidate_count", "evidence_count",
        ):
            values[name] = int(values[name])
        return ResearchJobRecord(**values)

    @staticmethod
    def _research_event(row: sqlite3.Row) -> ResearchEventRecord:
        values = dict(row)
        for name in ("ordinal", "completed_steps", "total_steps"):
            values[name] = int(values[name])
        return ResearchEventRecord(**values)

    @staticmethod
    def _review_criterion(row: sqlite3.Row) -> ReviewCriterionRecord:
        values = dict(row)
        for name in ("version_count", "current_version_number"):
            values[name] = int(values.get(name, 0))
        values["current_version_id"] = values.get("current_version_id") or ""
        return ReviewCriterionRecord(**values)

    @staticmethod
    def _review_criterion_version(row: sqlite3.Row) -> ReviewCriterionVersionRecord:
        values = dict(row)
        values["version_number"] = int(values["version_number"])
        return ReviewCriterionVersionRecord(**values)

    @staticmethod
    def _review_run(row: sqlite3.Row) -> ReviewRunRecord:
        values = dict(row)
        for name in (
            "attempts", "cancellation_requested", "snapshot_count", "reviewed_count",
            "included_count", "excluded_count", "attention_count",
        ):
            values[name] = int(values[name])
        return ReviewRunRecord(**values)

    @staticmethod
    def _review_decision(row: sqlite3.Row) -> ReviewDecisionRecord:
        values = dict(row)
        raw_citations = json.loads(values.pop("citations_json") or "[]")
        values["citations"] = tuple(
            dict(item) for item in raw_citations if isinstance(item, dict)
        )
        for name in ("ordinal", "validation_sample"):
            values[name] = int(values[name])
        return ReviewDecisionRecord(**values)

    @staticmethod
    def _analysis_run(row: sqlite3.Row) -> AnalysisRunRecord:
        values = dict(row)
        for name in (
            "source_count",
            "unit_count",
            "entity_count",
            "finding_count",
            "capped",
        ):
            values[name] = int(values[name])
        return AnalysisRunRecord(**values)

    @staticmethod
    def _review_finding(row: sqlite3.Row) -> ReviewFindingRecord:
        values = dict(row)
        values["active"] = int(values["active"])
        return ReviewFindingRecord(**values)

    @staticmethod
    def _review_finding_reference(
        row: sqlite3.Row,
    ) -> ReviewFindingReferenceRecord:
        values = dict(row)
        values["ordinal"] = int(values["ordinal"])
        values["unit_number"] = int(values["unit_number"])
        return ReviewFindingReferenceRecord(**values)

    @staticmethod
    def _matter_activity(row: sqlite3.Row) -> MatterActivityRecord:
        values = dict(row)
        values["locator"] = int(values["locator"])
        return MatterActivityRecord(**values)

"""SQLite workspace authority shared by all matter services."""

from __future__ import annotations

from case_intelligence.legacy_names import (
    LEGACY_STEM,
)

import hashlib
import json
import random
import re
import sqlite3
import threading
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from importlib import resources
from pathlib import Path
from typing import Callable, Mapping, Sequence

from .derived_text import presentation_text
from .store.access import AccessStoreMixin
from .store.access import AUTOMATIC_DISCOVERY_PRINCIPAL as AUTOMATIC_DISCOVERY_PRINCIPAL
from .store.analysis import AnalysisStoreMixin
from .store.catalog import CatalogStoreMixin
from .store.conversations import ConversationsStoreMixin
from .store.conversations import MATTER_ACTIVITY_KINDS as MATTER_ACTIVITY_KINDS
from .store.intake import IntakeStoreMixin
from .store.media import MediaStoreMixin
from .store.media import MAX_AUTOMATIC_MEDIA_SUMMARY_ATTEMPTS as MAX_AUTOMATIC_MEDIA_SUMMARY_ATTEMPTS
from .store.knowledge_services import KnowledgeServicesMixin
from .store.answer_scope import AnswerScopeMixin
from .store import (
    MAX_REPORT_CITATION_EXCERPT_CHARS as MAX_REPORT_CITATION_EXCERPT_CHARS,
    MAX_REPORT_SECTION_CITATIONS as MAX_REPORT_SECTION_CITATIONS,
    NOTEBOOK_ORIGINS as NOTEBOOK_ORIGINS,
    NOTEBOOK_STATUSES as NOTEBOOK_STATUSES,
    NOTEBOOK_TYPES as NOTEBOOK_TYPES,
    _IDENTIFIER,
    _SOURCE_SET,
    _NOTEBOOK_ITEM,
)
from .store.notebook import NotebookStoreMixin
from .store.reports import ReportsStoreMixin
# Re-export record types, exceptions, and the shared helper for existing importers.
from .store_records import (
    AnalysisRunRecord as AnalysisRunRecord,
    AnswerEventRecord as AnswerEventRecord,
    AnswerJobRecord as AnswerJobRecord,
    AnswerNotebookContextRecord as AnswerNotebookContextRecord,
    AuditEventRecord as AuditEventRecord,
    ConversationDeletionRecord as ConversationDeletionRecord,
    ConversationOrganizationRecord as ConversationOrganizationRecord,
    ConversationRecord as ConversationRecord,
    ConversationSummaryRecord as ConversationSummaryRecord,
    IngestJobRecord as IngestJobRecord,
    IngestPlanItemRecord as IngestPlanItemRecord,
    IngestPlanRecord as IngestPlanRecord,
    MatterActivityRecord as MatterActivityRecord,
    MatterLifecycleRecord as MatterLifecycleRecord,
    MatterMembershipRecord as MatterMembershipRecord,
    MatterNameConflict as MatterNameConflict,
    MatterReadinessRecord as MatterReadinessRecord,
    MatterRecord as MatterRecord,
    MatterRetentionRecord as MatterRetentionRecord,
    MediaClipRecord as MediaClipRecord,
    MediaJobRecord as MediaJobRecord,
    MediaSummaryRecord as MediaSummaryRecord,
    MediaTranscriptRecord as MediaTranscriptRecord,
    MessageRecord as MessageRecord,
    NotebookEditConflict as NotebookEditConflict,
    NotebookItemRecord as NotebookItemRecord,
    NotebookPageRecord as NotebookPageRecord,
    NotebookReferenceRecord as NotebookReferenceRecord,
    PrincipalPreferenceRecord as PrincipalPreferenceRecord,
    PrincipalRecord as PrincipalRecord,
    ReportCitationRecord as ReportCitationRecord,
    ReportEditConflict as ReportEditConflict,
    ReportRecord as ReportRecord,
    ReportSectionRecord as ReportSectionRecord,
    ResearchEventRecord as ResearchEventRecord,
    ResearchJobRecord as ResearchJobRecord,
    ReviewCriterionRecord as ReviewCriterionRecord,
    ReviewCriterionVersionRecord as ReviewCriterionVersionRecord,
    ReviewDecisionConflict as ReviewDecisionConflict,
    ReviewDecisionPageRecord as ReviewDecisionPageRecord,
    ReviewDecisionRecord as ReviewDecisionRecord,
    ReviewFindingRecord as ReviewFindingRecord,
    ReviewFindingReferenceRecord as ReviewFindingReferenceRecord,
    ReviewRunRecord as ReviewRunRecord,
    SessionRecord as SessionRecord,
    SourceCatalogPageRecord as SourceCatalogPageRecord,
    SourceCatalogRecord as SourceCatalogRecord,
    SourceCollectionRecord as SourceCollectionRecord,
    SourceFolderPageRecord as SourceFolderPageRecord,
    SourceFolderRecord as SourceFolderRecord,
    SourceOrganizationRecord as SourceOrganizationRecord,
    SourceSetRecord as SourceSetRecord,
    SpeakerMappingRecord as SpeakerMappingRecord,
    TranscriptSegmentRecord as TranscriptSegmentRecord,
    UploadItemRecord as UploadItemRecord,
    UploadSessionRecord as UploadSessionRecord,
    WorkspaceProblem as WorkspaceProblem,
    is_full_text_synthesis as is_full_text_synthesis,
)

_SLUG = re.compile(r"^m-[0-9a-f]{12}$")
_ANSWER_JOB = re.compile(r"^answer-job-[0-9a-f]{32}$")
_ANSWER_REQUEST = re.compile(r"^answer-request-[0-9a-f]{32}$")
_RESEARCH_JOB = re.compile(r"^research-job-[0-9a-f]{32}$")
_RESEARCH_REQUEST = re.compile(r"^research-request-[0-9a-f]{32}$")
_REVIEW_CRITERION = re.compile(r"^review-criterion-[0-9a-f]{32}$")
_REVIEW_CRITERION_VERSION = re.compile(r"^review-version-[0-9a-f]{32}$")
_REVIEW_RUN = re.compile(r"^review-run-[0-9a-f]{32}$")
_ANSWER_ACTIVE_STAGES = {"retrieving", "reranking", "generating", "verifying"}
PREFERENCE_THEMES = ("dark", "light")


class WorkspaceStore(
    AccessStoreMixin, AnalysisStoreMixin, CatalogStoreMixin,
    ConversationsStoreMixin, IntakeStoreMixin, MediaStoreMixin,
    NotebookStoreMixin, ReportsStoreMixin, AnswerScopeMixin, KnowledgeServicesMixin,
):
    """Own the shared lock and transactions. Evidence bytes stay in each matter store."""

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], datetime] | None = None,
        principal_enabled: Callable[[str, str], bool] | None = None,
    ) -> None:
        self.path = Path(path)
        if self.path.exists() and (self.path.is_symlink() or not self.path.is_file()):
            raise RuntimeError("workspace database path is unsafe")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.parent.is_symlink():
            raise RuntimeError("workspace database directory is unsafe")
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        # In-process ledger readers share admission/deletion serialization.
        self._text_review_export_leases: dict[str, int] = {}
        self._matter_readiness_cache: dict[
            str, tuple[tuple[int, int], MatterReadinessRecord]
        ] = {}
        self.connection = sqlite3.connect(
            self.path,
            check_same_thread=False,
            isolation_level="IMMEDIATE",
        )
        self.principal_enabled = principal_enabled or (lambda provider, subject: provider != "local")
        self.connection.create_function(
            f"{LEGACY_STEM}_principal_enabled", 2,
            lambda provider, subject: int(self.principal_enabled(provider, subject)),
        )
        self.connection.create_function(f"{LEGACY_STEM}_case_lifecycle_writer", 0, lambda: 2)
        self._case_cleanup_matter = None
        self.connection.create_function(f"{LEGACY_STEM}_case_content_cleanup", 1,
            lambda matter_id: int(self._case_cleanup_matter == matter_id))
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode = WAL")
        self.connection.execute("PRAGMA synchronous = FULL")
        self.connection.execute("PRAGMA busy_timeout = 5000")
        self.connection.execute("PRAGMA foreign_keys = ON")
        case_policy_exists = self._one(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workbench_case_policy'"
        ) is not None
        if case_policy_exists:
            # Upgrade writer fences before old idempotent backfills encounter
            # the previous writer version. No workers or recovery have started.
            from .case_lifecycle_migration import migrate_case_lifecycle
            migrate_case_lifecycle(self.connection)
        for name in (
            "migrations/sqlite/0002_milestone_a_workbench.sql",
            "migrations/sqlite/0003_scalable_ingestion.sql",
            "migrations/sqlite/0004_durable_answer_jobs.sql",
            "migrations/sqlite/0005_identity_membership_audit.sql",
            "migrations/sqlite/0006_oidc_auth_transactions.sql",
            "migrations/sqlite/0007_matter_lifecycle.sql",
            "migrations/sqlite/0008_conversation_organization.sql",
            "migrations/sqlite/0009_source_library.sql",
            "migrations/sqlite/0010_matter_notebook.sql",
            "migrations/sqlite/0011_matter_media.sql",
            "migrations/sqlite/0012_matter_media_purge_repair.sql",
            "migrations/sqlite/0013_media_transcript_summary.sql",
            "migrations/sqlite/0014_source_catalog.sql",
            "migrations/sqlite/0015_matter_review_analysis.sql",
            "migrations/sqlite/0016_report_builder.sql",
            "migrations/sqlite/0017_matter_retention_and_preferences.sql",
            "migrations/sqlite/0018_review_cockpit.sql",
            "migrations/sqlite/0019_fair_ingest_scheduling.sql",
            "migrations/sqlite/0020_processing_awareness.sql",
            "migrations/sqlite/0021_research_and_full_review.sql",
            "migrations/sqlite/0022_session_application_roles.sql",
            "migrations/sqlite/0023_review_conversation_continuity.sql",
            "migrations/sqlite/0024_review_source_content_basis.sql",
            "migrations/sqlite/0025_intake_receipts.sql",
            "migrations/sqlite/0026_source_byte_matches.sql",
            "migrations/sqlite/0027_report_compilation.sql",
            "migrations/sqlite/0028_full_text_review.sql",
            "migrations/sqlite/0029_report_compilation_basis.sql",
            "migrations/sqlite/0030_full_text_review_limits.sql",
            "migrations/sqlite/0031_team_groups.sql",
            "migrations/sqlite/0032_entity_workspace.sql",
        ):
            # The original organization backfill uses INSERT OR IGNORE, which
            # runs BEFORE INSERT fences even for an already existing row.
            if case_policy_exists and name.endswith("0008_conversation_organization.sql"):
                continue
            migration = resources.files("case_intelligence").joinpath(name).read_text(encoding="utf-8")
            self.connection.executescript(migration)
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            report_section_columns = {
                str(row[1]) for row in self.connection.execute("PRAGMA table_info(workbench_report_section)")
            }
            if "compilation_basis" not in report_section_columns:
                self.connection.execute(
                    "ALTER TABLE workbench_report_section ADD COLUMN compilation_basis TEXT NOT NULL DEFAULT ''"
                )
        if 'extractor_version' not in {row[1] for row in self.connection.execute('PRAGMA table_info(workbench_entity)')}:
            migration = resources.files("case_intelligence").joinpath("migrations/sqlite/0033_entity_discovery.sql").read_text(encoding="utf-8")
            self.connection.executescript('BEGIN IMMEDIATE;\n' + migration + '\nCOMMIT;')
        for name in ('0034_evidence_assertions.sql', '0035_matter_context_selection.sql',
                     '0036_answer_context.sql', '0037_automatic_entity_discovery.sql', '0038_matter_purpose.sql',
                     '0044_witness_inconsistency.sql'):
            migration = resources.files("case_intelligence").joinpath("migrations/sqlite/" + name).read_text(encoding="utf-8")
            self.connection.executescript('BEGIN IMMEDIATE;\n' + migration + '\nCOMMIT;')
        from .appearance import migrate_appearance
        migrate_appearance(self.connection)
        from .source_roles import migrate_source_roles
        migrate_source_roles(self.connection)
        from .case_lifecycle_migration import migrate_case_lifecycle
        from .case_lifecycle import CaseLifecycleRepository
        migrate_case_lifecycle(self.connection)
        self.case_lifecycle = CaseLifecycleRepository(self)
        from .full_text_review_budget import backfill_legacy_ledgers
        backfill_legacy_ledgers(self)
        session_columns = {
            str(row[1])
            for row in self.connection.execute("PRAGMA table_info(workbench_session)")
        }
        if "application_roles" not in session_columns:
            with self.connection:
                self.connection.execute(
                    "ALTER TABLE workbench_session ADD COLUMN application_roles "
                    "TEXT NOT NULL DEFAULT '[]'"
                )
        research_columns = {
            str(row[1])
            for row in self.connection.execute(
                "PRAGMA table_info(workbench_research_job)"
            )
        }
        with self.connection:
            if "conversation_id" not in research_columns:
                self.connection.execute(
                    "ALTER TABLE workbench_research_job ADD COLUMN conversation_id TEXT"
                )
            if "result_message_id" not in research_columns:
                self.connection.execute(
                    "ALTER TABLE workbench_research_job ADD COLUMN result_message_id TEXT"
                )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS workbench_research_job_conversation_idx "
                "ON workbench_research_job(matter_id,conversation_id,created_at DESC,job_id)"
            )
        catalog_columns = {
            str(row[1])
            for row in self.connection.execute(
                "PRAGMA table_info(workbench_source_catalog)"
            )
        }
        decision_columns = {
            str(row[1])
            for row in self.connection.execute(
                "PRAGMA table_info(workbench_review_decision)"
            )
        }
        with self.connection:
            if "content_basis_digest" not in catalog_columns:
                self.connection.execute(
                    "ALTER TABLE workbench_source_catalog ADD COLUMN "
                    "content_basis_digest TEXT NOT NULL DEFAULT '' "
                    "CHECK (content_basis_digest='' OR length(content_basis_digest)=64)"
                )
            if "source_basis_digest" not in decision_columns:
                self.connection.execute(
                    "ALTER TABLE workbench_review_decision ADD COLUMN "
                    "source_basis_digest TEXT NOT NULL DEFAULT '' "
                    "CHECK (source_basis_digest='' OR length(source_basis_digest)=64)"
                )
            # Any queued or running snapshot without a trustworthy same-version
            # content basis must not resume. Fail it durably and require a fresh
            # frozen population. Completed historical runs remain available.
            migration_now = self._now()
            legacy_active = self._rows(
                "SELECT run.run_id,run.reviewed_count,run.snapshot_count "
                "FROM workbench_review_run run WHERE run.state IN ('queued','running') "
                "AND EXISTS (SELECT 1 FROM workbench_review_decision decision "
                "WHERE decision.run_id=run.run_id "
                "AND decision.source_basis_digest='') AND run.matter_id IN ("
                "SELECT matter_id FROM workbench_matter_lifecycle WHERE state='active')"
            )
            legacy_message = (
                "This saved source check predates exact source-content tracking. "
                "Start a new source check to freeze the current sources."
            )
            for legacy in legacy_active:
                self.connection.execute(
                    "UPDATE workbench_review_run SET state='failed',stage='failed',"
                    "message=?,worker_id=NULL,finished_at=?,updated_at=? "
                    "WHERE run_id=? AND state IN ('queued','running')",
                    (legacy_message, migration_now, migration_now, legacy['run_id']),
                )
                self._append_review_event_locked(
                    str(legacy["run_id"]),
                    state="failed",
                    stage="failed",
                    message=legacy_message,
                    reviewed_count=int(legacy["reviewed_count"]),
                    snapshot_count=int(legacy["snapshot_count"]),
                    created_at=migration_now,
                )

    @contextmanager
    def _immediate(self):
        """Serialize admission before its first read, also across connections."""
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            yield

    def _one(self, query: str, parameters=(), *, snapshot: sqlite3.Connection | None = None) -> sqlite3.Row | None:
        with self._lock:
            reader = self.connection if snapshot is None else snapshot
            return reader.execute(query, parameters).fetchone()

    def _rows(self, query: str, parameters=(), *, snapshot: sqlite3.Connection | None = None) -> list[sqlite3.Row]:
        with self._lock:
            reader = self.connection if snapshot is None else snapshot
            return reader.execute(query, parameters).fetchall()

    def _touch_matter_locked(self, matter_id: str, now: str) -> None:
        self.connection.execute("UPDATE workbench_matter SET updated_at=? WHERE matter_id=?", (now, matter_id))

    def _job_authorized_locked(self, job: sqlite3.Row) -> bool:
        return self._one(
            "SELECT 1 FROM workbench_effective_membership membership "
            "JOIN workbench_principal principal ON principal.principal_id=membership.principal_id "
            "JOIN workbench_matter_lifecycle lifecycle ON lifecycle.matter_id=membership.matter_id "
            "WHERE membership.matter_id=? AND membership.principal_id=? "
            "AND membership.state='active' AND principal.active=1 AND lifecycle.state='active'",
            (job["matter_id"], job["actor_id"]),
        ) is not None

    def _state_counts(
        self, query: str, *, states=("queued", "running", "succeeded", "failed", "cancelled"),
    ) -> dict[str, int]:
        counts = dict.fromkeys(states, 0)
        counts.update(self._rows(query))
        return counts

    def _intake_receipts(self):
        from .intake_receipts import IntakeReceipts
        return IntakeReceipts(self)

    def _context_receipt(self, matter_id: str, job_id: str):
        from .answer_context import AnswerContextRepository
        with self._lock:
            return AnswerContextRepository(self).receipt(matter_id, job_id)

    def close(self) -> None:
        with self._lock:
            self.connection.close()

    def _now(self) -> str:
        return self._timestamp(self.current_time())

    def current_time(self) -> datetime:
        """Return the injected UTC clock without exposing mutable store state."""

        value = self._clock()
        if value.tzinfo is None:
            raise RuntimeError("workspace clock must be timezone-aware")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _timestamp(value: datetime) -> str:
        if value.tzinfo is None:
            raise ValueError("timestamp must be timezone-aware")
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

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

    def _research_job_row(self, job_id) -> sqlite3.Row | None:
        return self._one("SELECT * FROM workbench_research_job WHERE job_id=?", (job_id,))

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

    def _review_run_row(self, run_id) -> sqlite3.Row | None:
        return self._one("SELECT * FROM workbench_review_run WHERE run_id=?", (run_id,))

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

    def principal_preference(self, principal_id: str) -> PrincipalPreferenceRecord:
        from .appearance import read_preference
        return read_preference(self, principal_id)

    def set_principal_theme(self, principal_id: str, theme: str) -> PrincipalPreferenceRecord:
        from .appearance import set_preference
        return set_preference(self, principal_id, "theme", theme)

    def set_principal_accent(self, principal_id: str, accent: str) -> PrincipalPreferenceRecord:
        from .appearance import set_preference
        return set_preference(self, principal_id, "accent", accent)

    def create_matter(
        self,
        display_name: str,
        descriptor: str,
        owner_id: str,
        *,
        retention_days: int | None = None,
    ) -> MatterRecord:
        name = self._safe_text(display_name, label="Matter name", maximum=140)
        detail = self._safe_text(
            descriptor, label="Matter description", maximum=240, required=False
        )
        owner = self._safe_text(owner_id, label="Owner identity", maximum=100)
        principal = self.get_principal(owner)
        if not principal.active:
            raise WorkspaceProblem("The owner identity is not active.")
        if retention_days is not None and (
            isinstance(retention_days, bool)
            or not isinstance(retention_days, int)
            or not 1 <= retention_days <= 365
        ):
            raise WorkspaceProblem("Choose a review period between 1 and 365 days.")
        now_value = self.current_time()
        now = self._timestamp(now_value)
        matter_id = f"ci-matter-{uuid.uuid4().hex}"
        slug = f"m-{uuid.uuid4().hex[:12]}"
        with self._lock, self.connection:
            self.connection.execute(
                "INSERT INTO workbench_matter(matter_id,slug,display_name,descriptor,owner_id,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (matter_id, slug, name, detail, owner, now, now),
            )
            self.connection.execute(
                "INSERT INTO workbench_matter_lifecycle(matter_id,state,updated_at) "
                "VALUES (?,'active',?)",
                (matter_id, now),
            )
            # Legacy callers may supply their old review period; it is only a
            # check-in reminder now and never establishes a deletion deadline.
            next_check_in = self._timestamp(now_value + timedelta(days=retention_days or 90))
            self.connection.execute(
                "INSERT INTO workbench_case_policy(matter_id,mode,next_check_in_at,selected_by,created_at,updated_at) "
                "VALUES (?,'ongoing',?,?,?,?)", (matter_id, next_check_in, owner, now, now),
            )
            self._create_conversation_locked(
                matter_id,
                "Case review",
                now=now,
                actor_id=owner,
            )
            self.connection.execute(
                "INSERT INTO workbench_matter_membership("
                "matter_id,principal_id,role,state,granted_by,created_at,updated_at,revoked_at) "
                "VALUES (?,?,'owner','active',?,?,?,NULL)",
                (matter_id, owner, owner, now, now),
            )
        return MatterRecord(matter_id, slug, name, detail, owner, now, now)

    def rename_matter(
        self, slug: str, actor_id: str, display_name: str, *,
        expected_name: str, request_id: str, session_id: str | None = None,
        administrator_override: bool = False,
    ) -> MatterRecord:
        """Rename under already validated administrator authority, if needed.

        Serialize authorization, current-name comparison, mutation, and audit
        across connections. No source or derived-work identity changes.
        """
        if not _SLUG.fullmatch(slug):
            raise KeyError(slug)
        name = self._safe_text(display_name, label="Matter name", maximum=140)
        expected = self._safe_text(expected_name, label="Previous matter name", maximum=140)
        with self._immediate():
            row = self._one(
                "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
                "m.created_at,m.updated_at FROM workbench_matter m "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
                "JOIN workbench_principal p ON p.principal_id=? AND p.active=1 "
                "WHERE m.slug=? AND ml.state='active' AND (?=1 OR (m.owner_id=? "
                "AND EXISTS (SELECT 1 FROM workbench_effective_membership mm "
                "WHERE mm.matter_id=m.matter_id AND mm.principal_id=p.principal_id "
                "AND mm.role='owner' AND mm.state='active')))",
                (actor_id, slug, int(administrator_override), actor_id),
            )
            if row is None:
                raise KeyError(slug)
            matter = self._matter(row)
            if matter.display_name != expected:
                raise MatterNameConflict(
                    "The matter name changed while you were editing. Your proposed name is below. "
                    "Review the current name before saving again."
                )
            if name == matter.display_name:
                return matter
            self.connection.execute(
                "UPDATE workbench_matter SET display_name=?,updated_at=? WHERE matter_id=?",
                (name, self._now(), matter.matter_id),
            )
            self._append_audit_event_locked(
                actor_principal_id=actor_id, session_id=session_id,
                matter_id=matter.matter_id, request_id=request_id,
                action="matter.rename", outcome="success", object_type="matter",
                object_id=matter.matter_id,
                details={"role": "owner" if matter.owner_id == actor_id else "administrator"},
            )
            return self.get_active_matter(slug)

    def list_matters(self, principal_id: str) -> tuple[MatterRecord, ...]:
        principal = self._safe_text(principal_id, label="Principal identity", maximum=100)
        rows = self._rows(
            "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
            "m.created_at,m.updated_at FROM workbench_matter m "
            "JOIN workbench_effective_membership mm ON mm.matter_id=m.matter_id "
            "JOIN workbench_principal p ON p.principal_id=mm.principal_id "
            "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
            "WHERE mm.principal_id=? AND mm.state='active' AND p.active=1 "
            "AND ml.state='active' "
            "ORDER BY m.updated_at DESC,m.display_name",
            (principal,),
        )
        return tuple(self._matter(row) for row in rows)

    def all_matters(self) -> tuple[MatterRecord, ...]:
        rows = self._rows(
            "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
            "m.created_at,m.updated_at FROM workbench_matter m "
            "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
            "WHERE ml.state='active' ORDER BY m.updated_at DESC,m.display_name"
        )
        return tuple(self._matter(row) for row in rows)

    def closure_recovery_matters(
        self,
        actor_id: str,
        *,
        administrator_override: bool = False,
    ) -> tuple[MatterRecord, ...]:
        """List failed closures without restoring ordinary matter access."""

        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        principal = self.get_principal(actor)
        if not principal.active:
            return ()
        owner_clause = "" if administrator_override else "AND m.owner_id=? "
        parameters = () if administrator_override else (actor,)
        rows = self._rows(
            "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
            "m.created_at,m.updated_at FROM workbench_matter m "
            "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
            "WHERE ml.state='purge_failed' "
            + owner_clause
            + "ORDER BY ml.updated_at DESC,m.display_name",
            parameters,
        )
        return tuple(self._matter(row) for row in rows)

    def get_matter(self, slug: str, principal_id: str) -> MatterRecord:
        if not _SLUG.fullmatch(slug):
            raise KeyError(slug)
        row = self._one(
            "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
            "m.created_at,m.updated_at FROM workbench_matter m "
            "JOIN workbench_effective_membership mm ON mm.matter_id=m.matter_id "
            "JOIN workbench_principal p ON p.principal_id=mm.principal_id "
            "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
            "WHERE m.slug=? AND mm.principal_id=? AND mm.state='active' AND p.active=1 "
            "AND ml.state='active'",
            (slug, principal_id),
        )
        if row is None:
            raise KeyError(slug)
        return self._matter(row)

    def get_active_matter(self, slug: str) -> MatterRecord:
        if not _SLUG.fullmatch(slug):
            raise KeyError(slug)
        row = self._one(
            "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
            "m.created_at,m.updated_at FROM workbench_matter m "
            "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
            "WHERE m.slug=? AND ml.state='active'",
            (slug,),
        )
        if row is None:
            raise KeyError(slug)
        return self._matter(row)

    def active_matter_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(row[0] for row in self.connection.execute(
                "SELECT matter_id FROM workbench_matter_lifecycle WHERE state='active' ORDER BY matter_id"
            ))

    def get_matter_by_id(self, matter_id: str, principal_id: str | None = None) -> MatterRecord:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        with self._lock:
            if principal_id is None:
                row = self._one(
                    "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
                    "m.created_at,m.updated_at FROM workbench_matter m "
                    "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
                    "WHERE m.matter_id=? AND ml.state='active'",
                    (matter_id,),
                )
            else:
                row = self._one(
                    "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
                    "m.created_at,m.updated_at FROM workbench_matter m "
                    "JOIN workbench_effective_membership mm ON mm.matter_id=m.matter_id "
                    "JOIN workbench_principal p ON p.principal_id=mm.principal_id "
                    "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
                    "WHERE m.matter_id=? AND mm.principal_id=? "
                    "AND mm.state='active' AND p.active=1 AND ml.state='active'",
                    (matter_id, principal_id),
                )
        if row is None:
            raise KeyError(matter_id)
        return self._matter(row)

    def matter_lifecycle(self, matter_id: str) -> MatterLifecycleRecord:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        row = self._one(
            "SELECT matter_id,state,purge_id,requested_by,requested_at,finished_at,"
            "error_code,source_count,conversation_count,message_count,updated_at "
            "FROM workbench_matter_lifecycle WHERE matter_id=?",
            (matter_id,),
        )
        if row is None:
            raise KeyError(matter_id)
        return MatterLifecycleRecord(**row)

    def matter_retention(self, matter_id: str) -> MatterRetentionRecord | None:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        with self._lock:
            exists = self._one("SELECT 1 FROM workbench_matter WHERE matter_id=?", (matter_id,))
            if exists is None:
                raise KeyError(matter_id)
            row = self._one(
                "SELECT matter_id,expires_at,purge_after,scheduled_by,created_at,updated_at "
                "FROM workbench_matter_retention WHERE matter_id=?",
                (matter_id,),
            )
        return MatterRetentionRecord(**row) if row is not None else None

    def set_matter_retention(
        self,
        matter_id: str,
        actor_id: str,
        expires_at: datetime,
        *,
        administrator_override: bool = False,
    ) -> MatterRetentionRecord:
        raise WorkspaceProblem("End dates no longer schedule deletion. Use the matter check-in controls.")

    def due_matter_retentions(self) -> tuple[MatterRetentionRecord, ...]:
        """Compatibility inventory: no date is authorization for deletion."""
        return ()

    def matter_activity_at(self, matter_id: str) -> str:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        row = self._one(
            "SELECT MAX(activity_at) FROM ("
            "SELECT updated_at AS activity_at FROM workbench_matter WHERE matter_id=? "
            "UNION ALL SELECT updated_at FROM workbench_conversation WHERE matter_id=? "
            "UNION ALL SELECT updated_at FROM workbench_upload_session WHERE matter_id=? "
            "UNION ALL SELECT updated_at FROM workbench_ingest_job WHERE matter_id=? "
            "UNION ALL SELECT updated_at FROM workbench_answer_job WHERE matter_id=? "
            "UNION ALL SELECT updated_at FROM workbench_research_job WHERE matter_id=? "
            "UNION ALL SELECT updated_at FROM workbench_review_run WHERE matter_id=? "
            "UNION ALL SELECT updated_at FROM workbench_media_job WHERE matter_id=? "
            "UNION ALL SELECT updated_at FROM workbench_notebook_item WHERE matter_id=? "
            "UNION ALL SELECT updated_at FROM workbench_report WHERE matter_id=? "
            "UNION ALL SELECT updated_at FROM workbench_source_catalog WHERE matter_id=? "
            "UNION ALL SELECT updated_at FROM workbench_matter_activity WHERE matter_id=? "
            "UNION ALL SELECT updated_at FROM workbench_intake_receipt WHERE matter_id=?"
            ")",
            (matter_id,) * 13,
        )
        if row is None or row[0] is None:
            raise KeyError(matter_id)
        return str(row[0])

    def matter_for_closure(
        self,
        slug: str,
        actor_id: str,
        *,
        administrator_override: bool = False,
    ) -> tuple[MatterRecord, MatterLifecycleRecord]:
        if not _SLUG.fullmatch(slug):
            raise KeyError(slug)
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        principal = self.get_principal(actor)
        if not principal.active:
            if administrator_override:
                raise WorkspaceProblem("The administrator identity is not active.")
            raise KeyError(slug)
        owner_clause = "" if administrator_override else "AND m.owner_id=? "
        parameters = (slug,) if administrator_override else (slug, actor)
        row = self._one(
            "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
            "m.created_at,m.updated_at FROM workbench_matter m "
            "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
            "WHERE m.slug=? "
            + owner_clause
            + "AND ml.state IN ('active','closing','purging','purge_failed')",
            parameters,
        )
        if row is None:
            raise KeyError(slug)
        matter = self._matter(row)
        return matter, self.matter_lifecycle(matter.matter_id)

    def _active_matter_work_counts_locked(self, matter_id: str) -> dict[str, int]:
        """Count every durable worker that must finish before a matter purge.

        Callers hold ``self._lock``. Keeping this as one fail-closed inventory
        prevents the confirmation page and the transactional purge claim from
        drifting as new optional processing queues are added.
        """

        working = "state IN ('queued','running')"
        queries = {
            "ingestion": ("workbench_ingest_job", working),
            "answers": ("workbench_answer_job", working),
            "research": ("workbench_research_job", working),
            "reports": ("workbench_report_compilation_job", working),
            "reviews": ("workbench_review_run", working),
            "uploads": ("workbench_upload_item", "state IN ('pending','uploading','uploaded')"),
            "media": ("workbench_media_job", working),
            "overviews": ("workbench_media_summary", "state IN ('queued','running','stale')"),
            "analysis": ("workbench_analysis_run", "state='running'"),
        }
        return {
            name: int(
                self._one(
                    f"SELECT COUNT(*) FROM {table} WHERE matter_id=? AND {predicate}",
                    (matter_id,),
                )[0]
            )
            for name, (table, predicate) in queries.items()
        }

    def active_matter_work_counts(self, matter_id: str) -> dict[str, int]:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        with self._lock:
            return self._active_matter_work_counts_locked(matter_id)

    def matter_content_counts(self, matter_id: str) -> dict[str, int]:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        with self._lock:
            exists = self._one("SELECT 1 FROM workbench_matter WHERE matter_id=?", (matter_id,))
            if exists is None:
                raise KeyError(matter_id)
            conversations = int(
                self._one("SELECT COUNT(*) FROM workbench_conversation WHERE matter_id=?", (matter_id,))[0]
            )
            messages = int(
                self._one(
                    "SELECT COUNT(*) FROM workbench_message msg "
                    "JOIN workbench_conversation c ON c.conversation_id=msg.conversation_id "
                    "WHERE c.matter_id=?",
                    (matter_id,),
                )[0]
            )
            notebook_items = int(
                self._one("SELECT COUNT(*) FROM workbench_notebook_item WHERE matter_id=?", (matter_id,))[0]
            )
        return {
            "conversations": conversations,
            "messages": messages,
            "notebook_items": notebook_items,
        }

    def recover_interrupted_matter_purges(self) -> int:
        """Make an interrupted synchronous purge explicitly retryable on startup."""

        now = self._now()
        with self._lock, self.connection:
            return self.connection.execute(
                "UPDATE workbench_matter_lifecycle SET state='purge_failed',"
                "error_code='unknown',updated_at=? WHERE state='purging'",
                (now,),
            ).rowcount

    def begin_matter_purge(
        self, slug: str, actor_id: str, confirmed_name: str, *, source_count: int,
        administrator_override: bool = False, token: str | None = None,
        session_id: str | None = None, export_id: str | None = None,
        export_acknowledged: bool = False, current_snapshot_digest: str | None = None,
        mode: str = 'export_exit', no_backup_acknowledged: bool = False,
    ) -> tuple[MatterRecord, MatterLifecycleRecord]:
        """Compatibility entry point; raw manual deletion cannot bypass exit gates."""
        return self.case_lifecycle.claim_purge(
            slug, actor_id, confirmed_name, source_count=source_count, token=token,
            session_id=session_id, export_id=export_id, export_acknowledged=export_acknowledged,
            mode=mode, no_backup_acknowledged=no_backup_acknowledged,
            current_snapshot_digest=current_snapshot_digest, administrator_override=administrator_override,
        )

    def begin_due_matter_purge(
        self, matter_id: str, *, source_count: int
    ) -> tuple[MatterRecord, MatterLifecycleRecord] | None:
        """Dates never claim deletion, including retained legacy schedules."""
        return None

    def fail_matter_purge(
        self, matter_id: str, purge_id: str, error_code: str
    ) -> MatterLifecycleRecord:
        if error_code not in {
            "projection",
            "storage",
            "control_store",
            "media_playback",
            "media_processing",
            "clip_exports",
            "authority",
            "unknown",
        }:
            raise ValueError("invalid purge failure code")
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_matter_lifecycle SET state='purge_failed',error_code=?,"
                "updated_at=? WHERE matter_id=? AND purge_id=? AND state='purging'",
                (error_code, now, matter_id, purge_id),
            ).rowcount
        if changed != 1:
            raise KeyError(purge_id)
        return self.matter_lifecycle(matter_id)

    def complete_matter_purge(
        self, matter_id: str, purge_id: str
    ) -> MatterLifecycleRecord:
        now = self._now()
        with self._lock, self.connection, self.case_lifecycle.purge_cleanup(matter_id, purge_id):
            self.connection.execute("BEGIN IMMEDIATE")
            self.case_lifecycle.validate_purge(matter_id, purge_id)
            lifecycle = self._one(
                "SELECT state FROM workbench_matter_lifecycle "
                "WHERE matter_id=? AND purge_id=?",
                (matter_id, purge_id),
            )
            if lifecycle is None or lifecycle["state"] != "purging":
                raise KeyError(purge_id)
            self.connection.execute(
                "DELETE FROM workbench_report_compilation_job WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_answer_job WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_research_job WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_review_run WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_review_criterion WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_media_clip WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_media_job WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_report WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_review_finding WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_analysis_run WHERE matter_id=?", (matter_id,)
            )
            for table in ('workbench_entity_discovery_seen', 'workbench_entity_discovery_unit',
                          'workbench_entity_auto_discovery_unit', 'workbench_entity_reconciliation'):
                self.connection.execute(f"DELETE FROM {table} WHERE matter_id=?", (matter_id,))
            self.connection.execute('DELETE FROM workbench_matter_purpose WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_context_selection WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_witness_inconsistency_review WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_assertion WHERE matter_id=?', (matter_id,))
            self.connection.execute(
                "DELETE FROM workbench_entity WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_notebook_item WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_conversation WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_ingest_job WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_ingest_plan WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_intake_receipt WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_upload_session WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_source_set WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_source_organization WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_source_catalog WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_source_collection WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_job_matter_schedule WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_matter_activity WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_matter_group_grant WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "DELETE FROM workbench_matter_membership WHERE matter_id=?", (matter_id,)
            )
            self.connection.execute(
                "UPDATE workbench_matter SET display_name='Deleted matter',descriptor='',"
                "updated_at=? WHERE matter_id=?",
                (now, matter_id),
            )
            self.connection.execute(
                "DELETE FROM workbench_case_confirmation WHERE exit_id IN ("
                "SELECT exit_id FROM workbench_case_exit WHERE matter_id=?)", (matter_id,)
            )
            from .case_oidc import purge_records
            purge_records(self, matter_id)
            preserved_tables = {
                "workbench_audit_event",
                "workbench_matter",
                "workbench_matter_lifecycle",
                "workbench_matter_retention",
                "workbench_case_policy",
                "workbench_case_exit",
            }
            tables = self._rows(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name LIKE 'workbench_%'"
            )
            for table_row in tables:
                table = str(table_row[0])
                if not re.fullmatch(r"workbench_[a-z0-9_]+", table):
                    raise RuntimeError("workbench content table identity is invalid")
                columns = {
                    str(column[1])
                    for column in self.connection.execute(
                        f'PRAGMA table_info("{table}")'
                    )
                }
                if "matter_id" not in columns or table in preserved_tables:
                    continue
                remaining = int(
                    self._one(
                        f'SELECT COUNT(*) FROM "{table}" WHERE matter_id=?',
                        (matter_id,),
                    )[0]
                )
                if remaining:
                    raise RuntimeError("matter purge left workbench content behind")
            changed = self.connection.execute(
                "UPDATE workbench_matter_lifecycle SET state='deleted',finished_at=?,"
                "error_code=NULL,updated_at=? WHERE matter_id=? AND purge_id=? "
                "AND state='purging'",
                (now, now, matter_id, purge_id),
            ).rowcount
            self.connection.execute(
                "UPDATE workbench_case_exit SET state='deleted',updated_at=? "
                "WHERE matter_id=? AND purge_id=? AND state='confirmed'", (now, matter_id, purge_id)
            )
            if changed != 1:
                raise RuntimeError("matter purge state changed unexpectedly")
        return self.matter_lifecycle(matter_id)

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

    def _answer_job_row(self, job_id) -> sqlite3.Row | None:
        return self._one("SELECT * FROM workbench_answer_job WHERE job_id=?", (job_id,))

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
            self._one(
                "SELECT COALESCE(MAX(ordinal),0)+1 FROM workbench_answer_event WHERE job_id=?",
                (job_id,),
            )[0]
        )
        self.connection.execute(
            "INSERT INTO workbench_answer_event(job_id,ordinal,state,stage,message,created_at) "
            "VALUES (?,?,?,?,?,?)",
            (job_id, ordinal, state, stage, message, created_at),
        )

    def queue_answer_job(
        self,
        matter_id: str,
        conversation_id: str | None,
        actor_id: str,
        question: str,
        idempotency_key: str,
        source_set_id: str | None = None,
        notebook_mode: str | None = None,
        notebook_item_ids: Sequence[str] = (),
        *, use_saved_context: bool = False, snapshot_builder=None,
        check_authority=lambda: None,
    ) -> tuple[AnswerJobRecord, bool]:
        """Persist one question and its answer job in the same transaction.

        A missing conversation identifies an unsaved browser draft. In that
        case conversation creation, automatic titling, the first user message,
        and durable answer admission share this transaction. A repeated
        actor/matter request key resolves the first transaction after a lost
        HTTP response instead of creating an empty or duplicate conversation.
        """

        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        value = " ".join(
            self._safe_text(
                question,
                label="Question",
                maximum=2_000,
                multiline=True,
            ).split()
        )
        if not _ANSWER_REQUEST.fullmatch(idempotency_key):
            raise WorkspaceProblem("The answer request identifier is invalid.")
        scope_id = (source_set_id or "").strip() or None
        if scope_id is not None and not _SOURCE_SET.fullmatch(scope_id):
            raise WorkspaceProblem("The selected source set is invalid.")
        context_mode = (notebook_mode or "").strip().casefold() or None
        if context_mode not in {None, "confirmed", "selected"}:
            raise WorkspaceProblem("The selected notebook context is invalid.")
        context_item_ids = tuple(dict.fromkeys(
            str(item_id).strip() for item_id in notebook_item_ids if str(item_id).strip()
        ))
        if len(context_item_ids) > 50 or any(
            not _NOTEBOOK_ITEM.fullmatch(item_id) for item_id in context_item_ids
        ):
            raise WorkspaceProblem("Choose at most 50 valid notebook items.")
        if context_mode == "selected" and not context_item_ids:
            raise WorkspaceProblem("Choose at least one notebook item for answer context.")
        if context_mode != "selected" and context_item_ids:
            raise WorkspaceProblem("Selected notebook items require selected context mode.")
        if use_saved_context and (context_mode or context_item_ids):
            raise WorkspaceProblem("Choose saved matter context OR legacy notebook context, not simultaneous modes.")
        if use_saved_context and snapshot_builder is None:
            raise WorkspaceProblem("Saved context requires authorized snapshot admission.")
        now = self._now()
        job_id = f"answer-job-{uuid.uuid4().hex}"
        question_message_id = f"message-{uuid.uuid4().hex}"
        selected_conversation_id = (conversation_id or "").strip() or None
        # Serialize the idempotency lookup before creating a draft. Python's
        # sqlite context manager otherwise waits until the first INSERT to
        # begin its IMMEDIATE transaction, allowing two process-local
        # stores to observe the same missing key.
        with self._immediate():
            check_authority()
            self.membership(matter_id, actor)
            if selected_conversation_id is None:
                prior_draft = self._one(
                    "SELECT * FROM workbench_answer_job WHERE actor_id=? AND matter_id=? "
                    "AND idempotency_key=? ORDER BY created_at,job_id LIMIT 1",
                    (actor, matter_id, idempotency_key),
                )
                if prior_draft is not None:
                    selected_conversation_id = str(prior_draft["conversation_id"])
                else:
                    conversation = self._create_conversation_locked(
                        matter_id,
                        "New conversation",
                        now=now,
                        actor_id=actor,
                    )
                    selected_conversation_id = conversation.conversation_id
            existing = self._one(
                "SELECT * FROM workbench_answer_job WHERE actor_id=? AND matter_id=? "
                "AND conversation_id=? AND idempotency_key=?",
                (actor, matter_id, selected_conversation_id, idempotency_key),
            )
            if existing is not None:
                active = self._one(
                    "SELECT 1 FROM workbench_conversation c JOIN workbench_conversation_organization o ON o.conversation_id=c.conversation_id "
                    "WHERE c.matter_id=? AND c.conversation_id=? AND o.state='active'", (matter_id, selected_conversation_id))
                if active is None:
                    raise KeyError(selected_conversation_id)
                has_context = self._one('SELECT 1 FROM workbench_answer_context WHERE job_id=?', (existing['job_id'],)) is not None
                if has_context != use_saved_context:
                    raise WorkspaceProblem('That request already belongs to a different context mode.')
                existing_scope = self._one(
                    "SELECT source_set_id FROM workbench_answer_source_scope WHERE job_id=?",
                    (existing["job_id"],),
                )
                if existing["question"] != value or (
                    existing_scope["source_set_id"] if existing_scope is not None else None
                ) != scope_id:
                    raise WorkspaceProblem(
                        "That answer request already belongs to a different question or source scope."
                    )
                existing_notebook = self._one(
                    "SELECT mode FROM workbench_answer_notebook_scope WHERE job_id=?",
                    (existing["job_id"],),
                )
                existing_mode = (
                    existing_notebook["mode"] if existing_notebook is not None else None
                )
                if existing_mode != context_mode:
                    raise WorkspaceProblem(
                        "That answer request already belongs to different notebook context."
                    )
                if context_mode == "selected":
                    existing_ids = tuple(
                        row["notebook_item_id"]
                        for row in self._rows(
                            "SELECT notebook_item_id FROM workbench_answer_notebook_scope_item "
                            "WHERE job_id=? ORDER BY ordinal",
                            (existing["job_id"],),
                        )
                    )
                    if existing_ids != context_item_ids:
                        raise WorkspaceProblem(
                            "That answer request already belongs to different notebook context."
                        )
                return AnswerJobRecord(**existing), False
            bound = self._question_conversation_locked(matter_id, selected_conversation_id, actor)
            if scope_id is not None:
                scope = self._one(
                    "SELECT 1 FROM workbench_source_set s "
                    "JOIN workbench_source_set_item i ON i.source_set_id=s.source_set_id "
                    "WHERE s.source_set_id=? AND s.matter_id=? LIMIT 1",
                    (scope_id, matter_id),
                )
                if scope is None:
                    raise WorkspaceProblem(
                        "That source set is empty or no longer available."
                    )
            self._save_question_locked(
                matter_id, selected_conversation_id, bound, question_message_id, value, "{}", now,
            )
            self.connection.execute(
                "INSERT INTO workbench_answer_job("
                "job_id,matter_id,conversation_id,actor_id,idempotency_key,question,"
                "question_message_id,state,stage,message,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,'queued','queued',?,?,?)",
                (
                    job_id,
                    matter_id,
                    selected_conversation_id,
                    actor,
                    idempotency_key,
                    value,
                    question_message_id,
                    "Waiting for earlier saved work to finish.",
                    now,
                    now,
                ),
            )
            if scope_id is not None:
                self.connection.execute(
                    "INSERT INTO workbench_answer_source_scope(job_id,matter_id,source_set_id) "
                    "VALUES (?,?,?)",
                    (job_id, matter_id, scope_id),
                )
            if context_mode is not None:
                self._snapshot_notebook_scope_locked(
                    matter_id,
                    job_id,
                    context_mode,
                    context_item_ids,
                    now,
                )
            if use_saved_context:
                from .matter_context_repository import serialized
                snapshot = snapshot_builder()
                snapshot.update(job_id=job_id, conversation_id=selected_conversation_id, request_key=idempotency_key)
                encoded_snapshot = serialized(snapshot)
                if len(encoded_snapshot.encode('utf-8')) > 512 * 1024:
                    raise WorkspaceProblem('The complete submitted context exceeds its storage bound. Reduce the selection.')
                self.connection.execute('INSERT INTO workbench_answer_context VALUES (?,?,?)',
                                        (job_id, matter_id, encoded_snapshot))
            check_authority()
            self._append_answer_event_locked(
                job_id,
                state="queued",
                stage="queued",
                message="Request saved and queued.",
                created_at=now,
            )
            self.connection.execute(
                "UPDATE workbench_conversation SET updated_at=? "
                "WHERE conversation_id=? AND matter_id=?",
                (now, selected_conversation_id, matter_id),
            )
            self._touch_matter_locked(matter_id, now)
            row = self._answer_job_row(job_id)
        return AnswerJobRecord(**row), True

    def _actor_answer_row(self, job_id, matter_id, actor_id) -> sqlite3.Row | None:
        return self._one(
            "SELECT * FROM workbench_answer_job WHERE job_id=? AND matter_id=? AND actor_id=?",
            (job_id, matter_id, actor_id),
        )

    def get_answer_job(
        self, matter_id: str, actor_id: str, job_id: str
    ) -> AnswerJobRecord:
        if not _ANSWER_JOB.fullmatch(job_id):
            raise KeyError(job_id)
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        row = self._actor_answer_row(job_id, matter_id, actor)
        if row is None:
            raise KeyError(job_id)
        return AnswerJobRecord(**row)

    def answer_events(
        self, matter_id: str, actor_id: str, job_id: str
    ) -> tuple[AnswerEventRecord, ...]:
        self.get_answer_job(matter_id, actor_id, job_id)
        rows = self._rows(
            "SELECT job_id,ordinal,state,stage,message,created_at "
            "FROM workbench_answer_event WHERE job_id=? ORDER BY ordinal",
            (job_id,),
        )
        return tuple(AnswerEventRecord(**row) for row in rows)

    def latest_answer_job(
        self, matter_id: str, conversation_id: str, actor_id: str
    ) -> AnswerJobRecord | None:
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        row = self._one(
            "SELECT * FROM workbench_answer_job WHERE matter_id=? AND conversation_id=? "
            "AND actor_id=? ORDER BY created_at DESC,job_id DESC LIMIT 1",
            (matter_id, conversation_id, actor),
        )
        if row is None or row["result_message_id"] is not None:
            return None
        return AnswerJobRecord(**row)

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
        rows = self._rows(
            "SELECT * FROM workbench_answer_job WHERE matter_id=? AND actor_id=? "
            "ORDER BY updated_at DESC,job_id DESC LIMIT ?",
            (matter_id, actor, bounded),
        )
        return tuple(AnswerJobRecord(**row) for row in rows)

    def answer_jobs_for_actor(
        self, actor_id: str, *, limit: int = 150
    ) -> tuple[AnswerJobRecord, ...]:
        """Return recent personal answer work across active memberships."""

        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        bounded = min(max(int(limit), 1), 500)
        rows = self._rows(
            "SELECT j.* FROM workbench_answer_job j "
            "JOIN workbench_effective_membership mm ON mm.matter_id=j.matter_id "
            "AND mm.principal_id=? AND mm.state='active' "
            "JOIN workbench_matter_lifecycle ml ON ml.matter_id=j.matter_id "
            "AND ml.state='active' "
            "WHERE j.actor_id=? ORDER BY j.updated_at DESC,j.job_id DESC LIMIT ?",
            (actor, actor, bounded),
        )
        return tuple(AnswerJobRecord(**row) for row in rows)

    def recover_running_answer_jobs(self) -> int:
        """Requeue interrupted work, or complete an already-requested cancellation."""

        now = self._now()
        with self._immediate():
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
            row = self._one(
                "SELECT q.job_id FROM workbench_answer_job q "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=q.matter_id "
                "WHERE q.state='queued' AND ml.state='active' "
                "AND NOT EXISTS (SELECT 1 FROM workbench_answer_job r "
                "WHERE r.conversation_id=q.conversation_id AND r.state='running') "
                f"ORDER BY CASE WHEN {lane_last_claim} IS NULL THEN 0 ELSE 1 END, "
                f"{lane_last_claim},q.created_at,q.job_id LIMIT 1"
            )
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
            claimed = self._answer_job_row(row["job_id"])
        return AnswerJobRecord(**claimed)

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
            row = self._one(
                "SELECT state,cancellation_requested FROM workbench_answer_job WHERE job_id=?",
                (job_id,),
            )
        if row is None:
            raise KeyError(job_id)
        if int(row["cancellation_requested"]) or row["state"] == "cancelled":
            return False
        raise WorkspaceProblem("This answer request is no longer running.")

    def answer_cancellation_requested(self, job_id: str) -> bool:
        if not _ANSWER_JOB.fullmatch(job_id):
            raise KeyError(job_id)
        row = self._one(
            "SELECT cancellation_requested,state FROM workbench_answer_job WHERE job_id=?",
            (job_id,),
        )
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
        if len(encoded) > 100_000:
            raise WorkspaceProblem(
                "The answer and its source details exceed the save limit. "
                "Ask a narrower question or select fewer sources; existing work is retained."
            )
        now = self._now()
        with self._lock, self.connection:
            job = self._answer_job_row(job_id)
            if job is None:
                raise KeyError(job_id)
            if payload.get('recorded_context_job'):
                if payload['recorded_context_job'] != job_id or payload.get('recorded_context_attempt') != job['attempts']:
                    raise WorkspaceProblem('This answer worker was superseded before saving.')
            if job["state"] == "succeeded" and job["result_message_id"]:
                row = self._one(
                    "SELECT message_id,conversation_id,ordinal,role,content,payload_json,created_at "
                    "FROM workbench_message WHERE message_id=?",
                    (job["result_message_id"],),
                )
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
            if not self._job_authorized_locked(job):
                raise WorkspaceProblem(
                    "Access to this matter was removed before the answer could be saved."
                )
            message_id = f"message-{uuid.uuid4().hex}"
            ordinal = self._insert_message_locked(
                message_id, job["conversation_id"], "assistant", value, encoded, now,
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
            self._touch_matter_locked(job['matter_id'], now)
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
            row = self._answer_job_row(job_id)
            if row is None:
                raise KeyError(job_id)
            if expected_attempt is not None and row['attempts'] != expected_attempt:
                return AnswerJobRecord(**row)
            if row["state"] != "running":
                return AnswerJobRecord(**row)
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
            updated = self._answer_job_row(job_id)
        return AnswerJobRecord(**updated)

    def cancel_answer_job(
        self, matter_id: str, actor_id: str, job_id: str
    ) -> AnswerJobRecord:
        self.get_answer_job(matter_id, actor_id, job_id)
        now = self._now()
        with self._lock, self.connection:
            current = self._actor_answer_row(job_id, matter_id, actor_id)
            if current["state"] == "cancelled":
                return AnswerJobRecord(**current)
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
            updated = self._answer_job_row(job_id)
        return AnswerJobRecord(**updated)

    def retry_answer_job(
        self, matter_id: str, actor_id: str, job_id: str
    ) -> AnswerJobRecord:
        self.get_answer_job(matter_id, actor_id, job_id)
        now = self._now()
        with self._immediate():
            self.membership(matter_id, actor_id)
            current = self._actor_answer_row(job_id, matter_id, actor_id)
            if current is None:
                raise KeyError(job_id)
            if current["state"] in {"queued", "running"}:
                return AnswerJobRecord(**current)
            if current["state"] not in {"failed", "cancelled"}:
                raise WorkspaceProblem("This completed answer does not need to be retried.")
            self._require_idle_locked(matter_id, current["conversation_id"], retry_answer=job_id)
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
            updated = self._answer_job_row(job_id)
        return AnswerJobRecord(**updated)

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
        return self._state_counts(
            "SELECT state,COUNT(*) FROM workbench_answer_job GROUP BY state"
        )

    # Durable Deep Research -------------------------------------------------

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
            self._one(
                "SELECT COALESCE(MAX(ordinal),0)+1 FROM workbench_research_event WHERE job_id=?",
                (job_id,),
            )[0]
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
        # Admission across the answer and research tables must share the
        # same database write lock, including across process-local stores.
        with self._immediate():
            self.membership(matter_id, actor)
            if validate_locked is not None:
                validate_locked()
            existing = self._one(
                "SELECT * FROM workbench_research_job WHERE actor_id=? AND matter_id=? "
                "AND idempotency_key=?",
                (actor, matter_id, idempotency_key),
            )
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
                bound = self._question_conversation_locked(matter_id, conversation_ref, actor, research=True)
                question_message_id = f"message-{uuid.uuid4().hex}"
                request_payload = json.dumps(
                    {
                        "kind": "research-request",
                        "workflow": "research",
                        "research_job_id": job_id,
                    },
                    separators=(",", ":"),
                )
                self._save_question_locked(
                    matter_id, conversation_ref, bound, question_message_id, value, request_payload, now,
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
                    from .full_text_synthesis import validate_job_input
                    initial_row = self._research_job_row(job_id)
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
            self._touch_matter_locked(matter_id, now)
            if conversation_ref is not None:
                self.connection.execute(
                    "UPDATE workbench_conversation SET updated_at=? "
                    "WHERE conversation_id=? AND matter_id=?",
                    (now, conversation_ref, matter_id),
                )
            row = self._research_job_row(job_id)
        return self._research_job(row), True

    def research_job(
        self,
        matter_id: str,
        actor_id: str,
        job_id: str,
        *,
        administrator_override: bool = False,
    ) -> ResearchJobRecord:
        self._authorize_export_read(matter_id, actor_id, administrator_override=administrator_override)
        if not _RESEARCH_JOB.fullmatch(job_id or ""):
            raise KeyError(job_id)
        row = self._one(
            "SELECT * FROM workbench_research_job WHERE matter_id=? AND job_id=?",
            (matter_id, job_id),
        )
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
        self._authorize_export_read(matter_id, actor_id, administrator_override=administrator_override)
        bounded = min(max(int(limit), 1), 500)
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

        self._authorize_export_read(matter_id, actor_id, administrator_override=administrator_override)
        bounded = int(maximum)
        if bounded < 1 or bounded > 500:
            raise ValueError("final-bundle investigation bound is invalid")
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
        rows = self._rows(
            "SELECT * FROM workbench_research_event WHERE job_id=? ORDER BY ordinal", (job_id,)
        )
        return tuple(self._research_event(row) for row in rows)

    def recover_running_research_jobs(self) -> int:
        now = self._now()
        # Recovery may overlap a delayed worker on another connection.
        # Freeze its latest charged checkpoint before reading and requeueing.
        with self._immediate():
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
            row = self._one(
                "SELECT q.job_id FROM workbench_research_job q "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=q.matter_id "
                "WHERE q.state='queued' AND ml.state='active' "
                f"ORDER BY CASE WHEN {lane_last_claim} IS NULL THEN 0 ELSE 1 END,"
                f"{lane_last_claim},q.created_at,q.job_id LIMIT 1"
            )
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
            claimed = self._research_job_row(row["job_id"])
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
            row = self._research_job_row(job_id)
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
            row = self._one("SELECT total_steps FROM workbench_research_job WHERE job_id=?", (job_id,))
            self._append_research_event_locked(
                job_id, state="running", stage=stage, message=value,
                completed_steps=int(completed_steps), total_steps=int(row["total_steps"]),
                created_at=now,
            )
        return True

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
            row = self._one("SELECT total_steps FROM workbench_research_job WHERE job_id=?", (job_id,))
            self._append_research_event_locked(
                job_id, state="running", stage="searching", message=message,
                completed_steps=0, total_steps=int(row["total_steps"]), created_at=now,
            )
        return True

    def _reject_full_text_legacy_write_locked(self, job_id: str) -> None:
        row = self._one("SELECT plan_json,result_json FROM workbench_research_job WHERE job_id=?", (job_id,))
        if row is not None and is_full_text_synthesis(json.loads(row["plan_json"]), json.loads(row["result_json"])):
            raise WorkspaceProblem("Use the versioned full-text synthesis workflow to preserve its input and charged work.")

    def _validate_research_attempt_locked(self, job: ResearchJobRecord, *, stopping: bool = False) -> None:
        """Caller owns the write transaction; delayed workers cannot mutate a retry."""
        current = self._research_job_row(job.job_id)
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
            current = self._research_job_row(job_id)
            if current is not None and (is_full_text_synthesis(json.loads(current["plan_json"]), json.loads(current["result_json"]))
                    or is_full_text_synthesis(None, result)):
                if expected_job is None or validate_locked is None:
                    raise WorkspaceProblem("Full-text synthesis checkpoints require a validated active attempt.")
                from .full_text_synthesis import validate_job_input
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
            row = self._research_job_row(job_id)
        return self._research_job(row)

    def research_cancellation_requested(self, job_id: str) -> bool:
        if not _RESEARCH_JOB.fullmatch(job_id or ""):
            raise KeyError(job_id)
        row = self._one(
            "SELECT cancellation_requested,state FROM workbench_research_job WHERE job_id=?",
            (job_id,),
        )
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
        with self._immediate():
            if expected_job is not None:
                if expected_job.job_id != job_id:
                    raise WorkspaceProblem("The synthesis attempt does not match this job.")
                self._validate_research_attempt_locked(expected_job)
                if validate_locked is not None:
                    validate_locked()
            row = self._research_job_row(job_id)
            if row is None:
                raise KeyError(job_id)
            if (is_full_text_synthesis(json.loads(row["plan_json"]), json.loads(row["result_json"]))
                    or is_full_text_synthesis(None, result)):
                if expected_job is None or validate_locked is None:
                    raise WorkspaceProblem("Full-text synthesis completion requires a validated active attempt.")
                from .full_text_synthesis import validate_job_input
                current_job = self._research_job(row)
                validate_job_input(current_job)
                validate_job_input(current_job, result)
            if row["state"] == "succeeded":
                return self._research_job(row)
            if row["state"] != "running":
                raise WorkspaceProblem("This research run is no longer active.")
            if int(row["cancellation_requested"]):
                return self.fail_research_job(job_id, "Research cancelled.")
            if not self._job_authorized_locked(row):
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
                conversation = self._one(
                    "SELECT 1 FROM workbench_conversation c "
                    "JOIN workbench_conversation_organization o "
                    "ON o.conversation_id=c.conversation_id "
                    "WHERE c.conversation_id=? AND c.matter_id=? AND o.state='active'",
                    (conversation_id, row["matter_id"]),
                )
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
                self._insert_message_locked(
                    result_message_id, conversation_id, "assistant", summary, payload_json, now,
                )
                self.connection.execute(
                    "UPDATE workbench_conversation SET updated_at=? "
                    "WHERE conversation_id=? AND matter_id=?",
                    (now, conversation_id, row["matter_id"]),
                )
            self.connection.execute(
                "UPDATE workbench_research_job SET state='succeeded',stage='complete',"
                "result_json=?,completed_steps=total_steps,message='Research ready.',worker_id=NULL,"
                "result_message_id=?,finished_at=?,updated_at=? "
                "WHERE job_id=? AND state='running'",
                (encoded, result_message_id, now, now, job_id),
            )
            completed = self._research_job_row(job_id)
            self._append_research_event_locked(
                job_id, state="succeeded", stage="complete", message="Research ready.",
                completed_steps=int(completed["completed_steps"]), total_steps=int(completed["total_steps"]),
                created_at=now,
            )
            self._touch_matter_locked(completed['matter_id'], now)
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
            row = self._research_job_row(job_id)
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
            updated = self._research_job_row(job_id)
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
        # Take the database write lock before reloading the checkpoint.
        # Otherwise another store can save a charged request or node after
        # this read and cancellation can overwrite it with stale JSON.
        with self._immediate():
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
            row = self._research_job_row(job_id)
        return self._research_job(row)

    def retry_research_job(self, matter_id: str, actor_id: str, job_id: str, *, additional_passes: int = 0, expected_passes: int | None = None, checkpoint_is_stale: Callable[[ResearchJobRecord], bool] | None = None, validate_locked: Callable[[ResearchJobRecord], None] | None = None) -> ResearchJobRecord:
        """Retry with an optional source-frozen locator validator for current data."""
        from .review_budget import ReviewBudget
        if type(additional_passes) is not int or not 0 <= additional_passes <= 5:
            raise WorkspaceProblem("Choose between one and five additional passes.")
        job = self.research_job(matter_id, actor_id, job_id)
        if job.actor_id != actor_id:
            raise WorkspaceProblem("Only the reviewer who started this run can retry it.")
        now = self._now()
        with self._immediate():
            self.membership(matter_id, actor_id)
            current = self._one(
                "SELECT * FROM workbench_research_job WHERE job_id=? "
                "AND matter_id=? AND actor_id=?",
                (job_id, matter_id, actor_id),
            )
            if current is None:
                raise KeyError(job_id)
            full_text = is_full_text_synthesis(json.loads(current["plan_json"]), json.loads(current["result_json"]))
            if full_text:
                from .full_text_synthesis import validate_job_input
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
                existing = self._one(
                    "SELECT * FROM workbench_research_job WHERE matter_id=? AND actor_id=? AND idempotency_key=?",
                    (matter_id, actor_id, continuation_key),
                )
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
                self._require_idle_locked(matter_id, conversation_id, research=True, retry_research=job_id)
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
            row = self._research_job_row(job_id)
        return self._research_job(row)

    def research_counts(self) -> dict[str, int]:
        return self._state_counts(
            "SELECT state,COUNT(*) FROM workbench_research_job GROUP BY state"
        )

    # Criterion-driven Full Review -----------------------------------------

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
            self._touch_matter_locked(matter_id, now)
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
            current = self._one(
                "SELECT COALESCE(MAX(version_number),0)+1 FROM workbench_review_criterion_version "
                "WHERE matter_id=? AND criterion_id=?", (matter_id, criterion_id)
            )
            criterion = self._one(
                "SELECT 1 FROM workbench_review_criterion WHERE matter_id=? AND criterion_id=?",
                (matter_id, criterion_id),
            )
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
        rows = self._rows(
            self._criterion_select() + "WHERE c.matter_id=? GROUP BY c.criterion_id "
            "ORDER BY c.updated_at DESC,c.criterion_id", (matter_id,)
        )
        return tuple(self._review_criterion(row) for row in rows)

    def review_criterion(self, matter_id: str, criterion_id: str, *, _snapshot: sqlite3.Connection | None = None) -> ReviewCriterionRecord:
        if not _REVIEW_CRITERION.fullmatch(criterion_id or ""):
            raise KeyError(criterion_id)
        row = self._one(
            self._criterion_select() + "WHERE c.matter_id=? AND c.criterion_id=? "
            "GROUP BY c.criterion_id", (matter_id, criterion_id), snapshot=_snapshot,
        )
        if row is None:
            raise KeyError(criterion_id)
        return self._review_criterion(row)

    def review_criterion_version(
        self, matter_id: str, criterion_version_id: str, *, _snapshot: sqlite3.Connection | None = None
    ) -> ReviewCriterionVersionRecord:
        if not _REVIEW_CRITERION_VERSION.fullmatch(criterion_version_id or ""):
            raise KeyError(criterion_version_id)
        row = self._one(
            "SELECT * FROM workbench_review_criterion_version WHERE matter_id=? "
            "AND criterion_version_id=?", (matter_id, criterion_version_id), snapshot=_snapshot,
        )
        if row is None:
            raise KeyError(criterion_version_id)
        return self._review_criterion_version(row)

    def review_criterion_versions(
        self, matter_id: str, criterion_id: str
    ) -> tuple[ReviewCriterionVersionRecord, ...]:
        self.review_criterion(matter_id, criterion_id)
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
            self._one(
                "SELECT COALESCE(MAX(ordinal),0)+1 FROM workbench_review_event WHERE run_id=?",
                (run_id,),
            )[0]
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
        from .full_text_review import DEFAULT_TEXT_POLICY, TextReviewPolicy
        policy = text_policy or DEFAULT_TEXT_POLICY
        if not isinstance(policy, TextReviewPolicy):
            raise ValueError("Invalid full-text policy")
        with self._immediate():
            self.membership(matter_id, actor)
            scope_clause = (
                " AND EXISTS (SELECT 1 FROM workbench_source_set_item si WHERE "
                "si.matter_id=c.matter_id AND si.document_id=c.document_id AND si.source_set_id=?)"
                if scope_id is not None else ""
            )
            if review_mode == "full_text":
                from .full_text_review_budget import admit_locked, source_count_locked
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
            missing_basis = self._one(
                "SELECT 1 FROM workbench_source_catalog c "
                "WHERE c.matter_id=? AND c.source_state='ready' "
                "AND c.content_basis_digest=''" + scope_clause + " LIMIT 1",
                basis_parameters,
            )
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
                from .full_text_review import FullTextReviewLedger
                try:
                    FullTextReviewLedger(self).enable_locked(run_id, policy=policy, scope_clause=scope_clause,
                        scope_parameters=(scope_id,) if scope_id else ())
                except sqlite3.IntegrityError as exc:
                    from .full_text_review_budget import sql_limit
                    limit = sql_limit(exc)
                    if limit:
                        raise limit from exc
                    raise
            snapshot_count = int(
                self._one("SELECT COUNT(*) FROM workbench_review_decision WHERE run_id=?", (run_id,))[0]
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
            self._touch_matter_locked(matter_id, now)
            row = self._review_run_row(run_id)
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
        self._authorize_export_read(matter_id, actor_id, administrator_override=administrator_override)
        if not _REVIEW_RUN.fullmatch(run_id or ""):
            raise KeyError(run_id)
        row = self._one(
            "SELECT * FROM workbench_review_run WHERE matter_id=? AND run_id=?",
            (matter_id, run_id), snapshot=_snapshot,
        )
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
        self._authorize_export_read(matter_id, actor_id, administrator_override=administrator_override)
        bounded = min(max(int(limit), 1), 500)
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

        self._authorize_export_read(matter_id, actor_id, administrator_override=administrator_override)
        bounded = int(maximum)
        if bounded < 1 or bounded > 500:
            raise ValueError("final-bundle every-source-check bound is invalid")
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
        with self._immediate():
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
                    from .full_text_review_budget import charge_control_locked, TextReviewLimit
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
            selected = self._one(
                "SELECT q.run_id FROM workbench_review_run q JOIN workbench_matter_lifecycle ml "
                "ON ml.matter_id=q.matter_id WHERE q.state='queued' AND ml.state='active' "
                f"ORDER BY CASE WHEN {lane_last_claim} IS NULL THEN 0 ELSE 1 END,"
                f"{lane_last_claim},q.created_at,q.run_id LIMIT 1"
            )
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
            row = self._review_run_row(selected["run_id"])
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
        rows = self._rows(
            "SELECT * FROM workbench_review_decision WHERE run_id=? AND machine_decision='pending' "
            "ORDER BY ordinal LIMIT ?", (run_id, bounded_limit)
        )
        return tuple(self._review_decision(row) for row in rows)

    def review_cancellation_requested(self, run_id: str) -> bool:
        row = self._one(
            "SELECT cancellation_requested,state FROM workbench_review_run WHERE run_id=?", (run_id,)
        )
        if row is None:
            raise KeyError(run_id)
        return bool(row["cancellation_requested"] or row["state"] == "cancelled")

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
        now = self._now()
        with self._immediate():
            frozen = self._one(
                "SELECT item.matter_id,item.source_version_id,item.source_basis_digest,item.updated_at,"
                "run.actor_id,run.state,run.attempts,run.cancellation_requested,catalog.version_id AS current_version,"
                "catalog.content_basis_digest AS current_basis,catalog.source_state "
                "FROM workbench_review_decision item "
                "JOIN workbench_review_run run ON run.run_id=item.run_id "
                "LEFT JOIN workbench_source_catalog catalog "
                "ON catalog.matter_id=item.matter_id "
                "AND catalog.document_id=item.document_id "
                "WHERE item.run_id=? AND item.document_id=?",
                (run_id, document_id),
            )
            if frozen is None:
                raise KeyError(document_id)
            if expected_attempt is not None and (frozen["attempts"] != expected_attempt or frozen["state"] != "running" or frozen["cancellation_requested"]):
                raise WorkspaceProblem("This review attempt is no longer active.")
            now = self._review_decision_time(frozen["updated_at"])
            if frozen["state"] == "running":
                if not self._job_authorized_locked(frozen):
                    raise WorkspaceProblem(
                        "Access to this matter was removed during the every-source check."
                    )
            invalid_locator = any(
                citation.get("matter_id") != frozen["matter_id"]
                or citation.get("document_id") != document_id
                or citation.get("source_version_id") != frozen["source_version_id"]
                for citation in prepared_citations
            )
            source_changed = (
                frozen["current_version"] != frozen["source_version_id"]
                or frozen["source_state"] != "ready"
                or not frozen["source_basis_digest"]
                or frozen["current_basis"] != frozen["source_basis_digest"]
            )
            if source_changed or invalid_locator:
                decision = "needs_attention"
                reason = (
                    "This source changed after the source list was frozen, so its replacement was not reviewed."
                )
                error = "Run a new source check to evaluate the current source version."
                prepared_citations = []
            encoded = json.dumps(
                prepared_citations,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if len(encoded) > 100_000:
                raise ValueError("review citations are too large")
            changed = self.connection.execute(
                "UPDATE workbench_review_decision SET machine_decision=?,rationale=?,citations_json=?,"
                "error_message=?,updated_at=? WHERE run_id=? AND document_id=? "
                "AND machine_decision='pending'",
                (decision, reason, encoded, error, now, run_id, document_id),
            ).rowcount
            if changed != 1:
                row = self._review_run_row(run_id)
                if row is None:
                    raise KeyError(run_id)
                return self._review_run(row)
            changed_run = self.connection.execute(
                "UPDATE workbench_review_run SET reviewed_count=reviewed_count+1,"
                "included_count=included_count+?,excluded_count=excluded_count+?,"
                "attention_count=attention_count+?,updated_at=? "
                "WHERE run_id=? AND state='running'",
                (
                    1 if decision == "included" else 0,
                    1 if decision == "excluded" else 0,
                    1 if decision == "needs_attention" else 0,
                    now,
                    run_id,
                ),
            ).rowcount
            if changed_run != 1:
                raise WorkspaceProblem("This review run is no longer active.")
            updated = self._review_run_row(run_id)
            reviewed = int(updated["reviewed_count"])
            message = f"Reviewed {reviewed:,} of {int(updated['snapshot_count']):,} frozen sources."
            self.connection.execute(
                "UPDATE workbench_review_run SET message=?,updated_at=? WHERE run_id=?",
                (message, now, run_id),
            )
            updated = self._review_run_row(run_id)
            # Persist coarse progress milestones without creating 10,000 event rows.
            if reviewed == int(updated["snapshot_count"]) or reviewed == 1 or reviewed % 25 == 0:
                self._append_review_event_locked(
                    run_id, state="running", stage="reviewing", message=message,
                    reviewed_count=reviewed, snapshot_count=int(updated["snapshot_count"]),
                    created_at=now,
                )
        return self._review_run(updated)

    def finish_review_run(self, run_id: str, *, expected_attempt: int | None = None) -> ReviewRunRecord:
        now = self._now()
        with self._lock, self.connection:
            row = self._review_run_row(run_id)
            if row is None:
                raise KeyError(run_id)
            if expected_attempt is not None and row["attempts"] != expected_attempt:
                raise WorkspaceProblem("This review attempt is no longer active.")
            if row["state"] == "succeeded":
                return self._review_run(row)
            if row["state"] != "running":
                raise WorkspaceProblem("This review run is no longer active.")
            pending = int(
                self._one(
                    "SELECT COUNT(*) FROM workbench_review_decision WHERE run_id=? "
                    "AND machine_decision='pending'", (run_id,)
                )[0]
            )
            if pending:
                raise WorkspaceProblem("The frozen review population is not complete.")
            if int(row["cancellation_requested"]):
                return self.fail_review_run(run_id, "Review cancelled.")
            if not self._job_authorized_locked(row):
                raise WorkspaceProblem(
                    "Access to this matter was removed before the every-source check could be completed."
                )
            message = (
                f"Every-source check complete: {int(row['included_count']):,} included, "
                f"{int(row['excluded_count']):,} excluded, "
                f"{int(row['attention_count']):,} need attention."
            )
            self.connection.execute(
                "UPDATE workbench_review_run SET state='succeeded',stage='complete',message=?,"
                "worker_id=NULL,finished_at=?,updated_at=? WHERE run_id=? AND state='running'",
                (message, now, now, run_id),
            )
            updated = self._review_run_row(run_id)
            self._append_review_event_locked(
                run_id, state="succeeded", stage="complete", message=message,
                reviewed_count=int(updated["reviewed_count"]),
                snapshot_count=int(updated["snapshot_count"]), created_at=now,
            )
            self._touch_matter_locked(updated['matter_id'], now)
        return self._review_run(updated)

    def mark_review_decision_source_changed(
        self, run_id: str, document_id: str
    ) -> ReviewRunRecord:
        """Content-minimize a completed decision whose frozen source changed."""

        now = self._now()
        with self._immediate():
            row = self._one(
                "SELECT item.machine_decision,item.updated_at,run.state FROM workbench_review_decision item "
                "JOIN workbench_review_run run ON run.run_id=item.run_id "
                "WHERE item.run_id=? AND item.document_id=?",
                (run_id, document_id),
            )
            if row is None:
                raise KeyError(document_id)
            now = self._review_decision_time(row["updated_at"])
            prior = str(row["machine_decision"])
            if row["state"] != "running" or prior == "pending":
                raise WorkspaceProblem("This source check is not ready to be finalized.")
            if prior != "needs_attention":
                changed = self.connection.execute(
                    "UPDATE workbench_review_decision SET machine_decision='needs_attention',"
                    "rationale=?,citations_json='[]',error_message=?,updated_at=? "
                    "WHERE run_id=? AND document_id=? AND machine_decision=?",
                    (
                        "This source changed after the frozen decision was prepared, so its replacement was not reviewed.",
                        "Run a new source check to evaluate the current source version.",
                        now,
                        run_id,
                        document_id,
                        prior,
                    ),
                ).rowcount
                if changed != 1:
                    raise WorkspaceProblem("This source decision changed unexpectedly.")
                self.connection.execute(
                    "UPDATE workbench_review_run SET included_count=included_count-?,"
                    "excluded_count=excluded_count-?,attention_count=attention_count+1,"
                    "updated_at=? WHERE run_id=? AND state='running'",
                    (
                        1 if prior == "included" else 0,
                        1 if prior == "excluded" else 0,
                        now,
                        run_id,
                    ),
                )
            else:
                self.connection.execute(
                    "UPDATE workbench_review_decision SET rationale=?,citations_json='[]',"
                    "error_message=?,updated_at=? "
                    "WHERE run_id=? AND document_id=?",
                    (
                        "This source changed after the frozen decision was prepared, so its replacement was not reviewed.",
                        "Run a new source check to evaluate the current source version.",
                        now,
                        run_id,
                        document_id,
                    ),
                )
            updated = self._review_run_row(run_id)
        return self._review_run(updated)

    def fail_review_run(self, run_id: str, message: str, *, expected_attempt: int | None = None) -> ReviewRunRecord:
        value = self._safe_text(message, label="Review status", maximum=240, required=False)
        now = self._now()
        with self._lock, self.connection:
            row = self._review_run_row(run_id)
            if row is None:
                raise KeyError(run_id)
            if expected_attempt is not None and row["attempts"] != expected_attempt:
                return self._review_run(row)
            if row["state"] != "running":
                return self._review_run(row)
            cancelled = bool(row["cancellation_requested"]) or value == "Review cancelled."
            state, stage = ("cancelled", "cancelled") if cancelled else ("failed", "failed")
            final_message = "Review cancelled." if cancelled else (value or "Review could not be completed.")
            self.connection.execute(
                "UPDATE workbench_review_run SET state=?,stage=?,message=?,worker_id=NULL,"
                "finished_at=?,updated_at=? WHERE run_id=? AND state='running'",
                (state, stage, final_message, now, now, run_id),
            )
            updated = self._review_run_row(run_id)
            self._append_review_event_locked(
                run_id, state=state, stage=stage, message=final_message,
                reviewed_count=int(updated["reviewed_count"]),
                snapshot_count=int(updated["snapshot_count"]), created_at=now,
            )
        return self._review_run(updated)

    def cancel_review_run(self, matter_id: str, actor_id: str, run_id: str) -> ReviewRunRecord:
        run = self.review_run(matter_id, actor_id, run_id)
        if run.actor_id != actor_id:
            raise WorkspaceProblem("Only the reviewer who started this run can cancel it.")
        now = self._now()
        with self._immediate():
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
            row = self._review_run_row(run_id)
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
        with self._immediate():
            self.membership(matter_id, actor_id)
            run = self.review_run(matter_id, actor_id, run_id)
            if run.state in {"queued", "running"}:
                return run
            if run.state not in {"failed", "cancelled"}:
                raise WorkspaceProblem("This completed review does not need to be retried.")
            from .full_text_review_budget import policy_for, reacquire_locked
            if self._one("SELECT 1 FROM workbench_text_review WHERE run_id=?", (run_id,)):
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
            row = self._review_run_row(run_id)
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
                self._one(
                    "SELECT COUNT(*) FROM workbench_review_decision WHERE " + where,
                    parameters,
                )[0]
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
        row = self._one(
            "SELECT * FROM workbench_review_decision WHERE run_id=? AND document_id=?",
            (run_id, self._source_document_id(document_id)),
        )
        if row is None:
            raise KeyError(document_id)
        return self._review_decision(row)

    def _require_review_run_locked(self, matter_id, run_id, snapshot):
        if self._one(
            "SELECT 1 FROM workbench_review_run WHERE matter_id=? AND run_id=?",
            (matter_id, run_id), snapshot=snapshot,
        ) is None:
            raise KeyError(run_id)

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
        self._authorize_export_read(matter_id, actor_id, administrator_override=administrator_override)
        if not _REVIEW_RUN.fullmatch(run_id or ""):
            raise KeyError(run_id)
        bounded = min(max(int(limit), 1), 100_000)
        cursor = max(int(after_ordinal), 0)
        with self._lock:
            self._require_review_run_locked(matter_id, run_id, _snapshot)
            rows = self._rows(
                "SELECT * FROM workbench_review_decision WHERE run_id=? AND ordinal>? "
                "ORDER BY ordinal LIMIT ?", (run_id, cursor, bounded), snapshot=_snapshot,
            )
        return tuple(self._review_decision(row) for row in rows)

    def _review_decision_time(self, previous: str) -> str:
        earlier = datetime.fromisoformat(previous.replace("Z", "+00:00"))
        return self._timestamp(max(self.current_time(), earlier + timedelta(microseconds=1)))

    def adjudicate_review_decision(
        self, matter_id: str, actor_id: str, run_id: str, document_id: str, *,
        human_decision: str, expected_updated_at: str, note: str = "",
    ) -> ReviewDecisionRecord:
        if human_decision not in {"agree", "include", "exclude", "uncertain"}:
            raise WorkspaceProblem("Choose agree, include, exclude, or uncertain.")
        comment = self._safe_text(
            note, label="Validation note", maximum=2_000, required=False, multiline=True
        )
        with self._immediate():
            actor = self.membership(matter_id, actor_id).principal_id
            current = self.review_decision(matter_id, actor, run_id, document_id)
            if not expected_updated_at or expected_updated_at != current.updated_at:
                raise ReviewDecisionConflict(
                    "This source review changed since the page was opened. Compare the saved review before trying again."
                )
            if current.machine_decision == "pending":
                raise WorkspaceProblem("This source decision is still pending. Wait for it to finish before reviewing it.")
            now = self._review_decision_time(current.updated_at)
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
        self._authorize_export_read(matter_id, actor_id, administrator_override=administrator_override)
        if not _REVIEW_RUN.fullmatch(run_id or ""):
            raise KeyError(run_id)
        with self._lock:
            self._require_review_run_locked(matter_id, run_id, _snapshot)
            rows = self._rows(
                "SELECT machine_decision,human_decision FROM workbench_review_decision "
                "WHERE run_id=? AND validation_sample=1 AND human_decision<>''",
                (run_id,), snapshot=_snapshot,
            )
            sample_total = self._one(
                "SELECT COUNT(*) FROM workbench_review_decision WHERE run_id=? "
                "AND validation_sample=1", (run_id,), snapshot=_snapshot,
            )[0]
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
        return self._state_counts(
            "SELECT state,COUNT(*) FROM workbench_review_run GROUP BY state"
        )

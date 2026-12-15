"""Connection ownership, schema upgrades and composition of the workspace repositories."""

from __future__ import annotations

from case_intelligence.legacy_names import (
    LEGACY_STEM,
)

from functools import cache
import hashlib
import inspect
import sqlite3
import threading

from datetime import datetime, timezone
from importlib import resources
from pathlib import Path
from typing import Callable, Sequence

from .sqlite_store import (
    read_rows,
    run_workspace_migrations,
    split_migration_sql,
    workspace_schema_stamp,
)
from .matter_authority import check_transaction_connection
from .store.knowledge_services import KnowledgeServicesMixin
from .store.answer_scope import AnswerScopeMixin
from .store import (
    MAX_REPORT_CITATION_EXCERPT_CHARS as MAX_REPORT_CITATION_EXCERPT_CHARS,
    MAX_REPORT_SECTION_CITATIONS as MAX_REPORT_SECTION_CITATIONS,
    NOTEBOOK_ORIGINS as NOTEBOOK_ORIGINS,
    NOTEBOOK_STATUSES as NOTEBOOK_STATUSES,
    NOTEBOOK_TYPES as NOTEBOOK_TYPES,
)
from .store.model_grants import ModelGrantStoreMixin
from .store.notebook import NotebookStoreMixin
from .store.reports import ReportsStoreMixin
from .store.access import AccessStoreMixin
from .store.conversations import ConversationsStoreMixin
from .store.ingestion import IngestionStoreMixin
from .store.media import MediaStoreMixin
from .store.catalog import CatalogStoreMixin
from .store.analysis import AnalysisStoreMixin
from .store.answers import AnswersStoreMixin
from .store.constraints import (
    AUTOMATIC_DISCOVERY_PRINCIPAL as AUTOMATIC_DISCOVERY_PRINCIPAL,
    MATTER_ACTIVITY_KINDS as MATTER_ACTIVITY_KINDS,
    MAX_AUTOMATIC_MEDIA_SUMMARY_ATTEMPTS as MAX_AUTOMATIC_MEDIA_SUMMARY_ATTEMPTS,
)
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
from .store.row_decoders import RecordDecoderMixin
from .store.matters import INCOMPLETE_PORTABLE_IMPORT as INCOMPLETE_PORTABLE_IMPORT, MatterStoreMixin
from .store.admissions import AdmissionStoreMixin
from .store.research import ResearchStoreMixin
from .store.research_attempts import ResearchAttemptMixin
from .store.review import ReviewStoreMixin


@cache
def _workspace_migration_catalog():
    base = []
    for name in (
        "migrations/sqlite/0002_milestone_a_workbench.sql", "migrations/sqlite/0003_scalable_ingestion.sql",
        "migrations/sqlite/0004_durable_answer_jobs.sql", "migrations/sqlite/0005_identity_membership_audit.sql",
        "migrations/sqlite/0006_oidc_auth_transactions.sql", "migrations/sqlite/0007_matter_lifecycle.sql",
        "migrations/sqlite/0008_conversation_organization.sql", "migrations/sqlite/0009_source_library.sql",
        "migrations/sqlite/0010_matter_notebook.sql", "migrations/sqlite/0011_matter_media.sql",
        "migrations/sqlite/0012_matter_media_purge_repair.sql", "migrations/sqlite/0013_media_transcript_summary.sql",
        "migrations/sqlite/0014_source_catalog.sql", "migrations/sqlite/0015_matter_review_analysis.sql",
        "migrations/sqlite/0016_report_builder.sql", "migrations/sqlite/0017_matter_retention_and_preferences.sql",
        "migrations/sqlite/0018_review_cockpit.sql", "migrations/sqlite/0019_fair_ingest_scheduling.sql",
        "migrations/sqlite/0020_processing_awareness.sql", "migrations/sqlite/0021_research_and_full_review.sql",
        "migrations/sqlite/0022_session_application_roles.sql", "migrations/sqlite/0023_review_conversation_continuity.sql",
        "migrations/sqlite/0024_review_source_content_basis.sql", "migrations/sqlite/0025_intake_receipts.sql",
        "migrations/sqlite/0026_source_byte_matches.sql", "migrations/sqlite/0027_report_compilation.sql",
        "migrations/sqlite/0028_full_text_review.sql", "migrations/sqlite/0029_report_compilation_basis.sql",
        "migrations/sqlite/0030_full_text_review_limits.sql", "migrations/sqlite/0031_team_groups.sql",
        "migrations/sqlite/0032_entity_workspace.sql",
    ):
        sql = resources.files("case_intelligence").joinpath(name).read_text(encoding="utf-8")
        base.append((name, split_migration_sql(sql, name)))
    entity_discovery = split_migration_sql(
        resources.files("case_intelligence").joinpath("migrations/sqlite/0033_entity_discovery.sql").read_text(encoding="utf-8"),
        "migrations/sqlite/0033_entity_discovery.sql",
    )
    later = []
    for name in (
        "0034_evidence_assertions.sql", "0035_matter_context_selection.sql", "0036_answer_context.sql",
        "0037_automatic_entity_discovery.sql", "0038_matter_purpose.sql", "0044_witness_inconsistency.sql",
        "0045_discovery_review_view.sql", "0046_discovery_review_identifier.sql",
        "0047_discovery_identifier_case_uniqueness.sql", "0048_discovery_review_codes.sql",
        "0049_discovery_review_index.sql", "0050_discovery_dat_opt.sql", "0051_external_model_grants.sql",
    ):
        sql = resources.files("case_intelligence").joinpath("migrations/sqlite/" + name).read_text(encoding="utf-8")
        later.append((name, split_migration_sql(sql, name)))
    conditional = {}
    for name in (
        "migrations/sqlite/0052_speech_model_grants.sql",
        "migrations/sqlite/0053_intake_dat_profile.sql",
        "migrations/sqlite/0056_review_sweep.sql",
    ):
        sql = resources.files("case_intelligence").joinpath(name).read_text(encoding="utf-8")
        conditional[name] = split_migration_sql(sql, name)
    catalog = (tuple(base), entity_discovery, tuple(later), conditional)
    hasher = hashlib.sha256()
    for name, stmts in (*base, ("0033", entity_discovery), *later, *sorted(conditional.items())):
        hasher.update(name.encode("utf-8"))
        for stmt in stmts:
            hasher.update(stmt.encode("utf-8"))
    return catalog, hasher.hexdigest()


@cache
def _migration_extra_fingerprint() -> str:
    from .appearance import _appearance_migration_statements
    from .case_lifecycle_guards import install_content_guards
    from .case_lifecycle_migration import _case_lifecycle_migrations
    from .source_roles import _source_role_migrations

    hasher = hashlib.sha256()
    for stmt in _appearance_migration_statements():
        hasher.update(stmt.encode("utf-8"))
    for key, stmts in sorted(_source_role_migrations().items()):
        hasher.update(key.encode("utf-8"))
        for stmt in stmts:
            hasher.update(stmt.encode("utf-8"))
    for key, stmts in sorted(_case_lifecycle_migrations().items()):
        hasher.update(key.encode("utf-8"))
        for stmt in stmts:
            hasher.update(stmt.encode("utf-8"))
    hasher.update(inspect.getsource(install_content_guards).encode("utf-8"))
    return hasher.hexdigest()


class WorkspaceStore(
    RecordDecoderMixin, MatterStoreMixin, AdmissionStoreMixin, ResearchStoreMixin, ResearchAttemptMixin,
    ReviewStoreMixin,
    ModelGrantStoreMixin, NotebookStoreMixin, ReportsStoreMixin, AnswerScopeMixin,
    KnowledgeServicesMixin, AccessStoreMixin, ConversationsStoreMixin, IngestionStoreMixin,
    MediaStoreMixin, CatalogStoreMixin, AnalysisStoreMixin, AnswersStoreMixin,
):
    """One SQLite control store and transaction lock per workspace."""

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], datetime] | None = None,
        principal_enabled: Callable[[str, str], bool] | None = None,
    ) -> None:
        check_transaction_connection()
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
        self.connection.execute("PRAGMA temp_store = MEMORY")
        self.connection.execute("PRAGMA cache_size = -32768")

        catalog, catalog_fp = _workspace_migration_catalog()
        extra_fp = _migration_extra_fingerprint()
        schema_version = int(self.connection.execute("PRAGMA schema_version").fetchone()[0])
        user_version = int(self.connection.execute("PRAGMA user_version").fetchone()[0])
        if schema_version > 0 and user_version == workspace_schema_stamp(
            schema_version, catalog_fingerprint=catalog_fp, extra_fingerprint=extra_fp
        ):
            if self.connection.execute(
                "SELECT 1 FROM workbench_case_policy WHERE policy_version NOT IN (1,2) LIMIT 1"
            ).fetchone():
                raise RuntimeError("Unsupported case lifecycle policy version.")
        else:
            from .appearance import migrate_appearance
            from .case_lifecycle_guards import install_content_guards
            from .case_lifecycle_migration import migrate_case_lifecycle
            from .source_roles import migrate_source_roles

            run_workspace_migrations(
                self.connection,
                catalog=catalog,
                catalog_fingerprint=catalog_fp,
                extra_fingerprint=extra_fp,
                migrate_appearance=migrate_appearance,
                migrate_source_roles=migrate_source_roles,
                migrate_case_lifecycle=migrate_case_lifecycle,
                install_content_guards=install_content_guards,
            )

        from .case_lifecycle import CaseLifecycleRepository
        self.case_lifecycle = CaseLifecycleRepository(self)
        from .full_text_review_budget import backfill_legacy_ledgers
        backfill_legacy_ledgers(self)
        self._fail_legacy_active_reviews()

    def _fail_legacy_active_reviews(self) -> None:
        # Any queued or running snapshot without a trustworthy same-version
        # content basis must not resume. Fail it durably and require a fresh
        # frozen population. Completed historical runs remain available.
        legacy_query = (
            "SELECT run.run_id,run.reviewed_count,run.snapshot_count "
            "FROM workbench_review_run run WHERE run.state IN ('queued','running') "
            "AND EXISTS (SELECT 1 FROM workbench_review_decision decision "
            "WHERE decision.run_id=run.run_id "
            "AND decision.source_basis_digest='') AND run.matter_id IN ("
            "SELECT matter_id FROM workbench_matter_lifecycle WHERE state='active')"
        )
        if self.connection.execute(legacy_query + " LIMIT 1").fetchone() is None:
            return
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            migration_now = self._now()
            legacy_active = self._rows(legacy_query)
            legacy_message = (
                "This saved source check predates exact source-content tracking. "
                "Start a new source check to freeze the current sources."
            )
            for legacy in legacy_active:
                self.connection.execute(
                    "UPDATE workbench_review_run SET state='failed',stage='failed',"
                    "message=?,worker_id=NULL,finished_at=?,updated_at=? "
                    "WHERE run_id=? AND state IN ('queued','running')",
                    (
                        legacy_message,
                        migration_now,
                        migration_now,
                        legacy["run_id"],
                    ),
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

    @property
    def connection(self) -> sqlite3.Connection:
        check_transaction_connection(self._connection)
        return self._connection

    @connection.setter
    def connection(self, value: sqlite3.Connection) -> None:
        check_transaction_connection()
        self._connection = value

    def close(self) -> None:
        with self._lock:
            self.connection.close()

    def _rows(
        self, statement: str, parameters: Sequence[object] = (),
        *, _snapshot: sqlite3.Connection | None = None,
    ) -> list[sqlite3.Row]:
        """Take the complete result on this connection before releasing the caller's lock."""
        connection = _snapshot if _snapshot is not None else self.connection
        return read_rows(connection, statement, parameters)

    def _now(self) -> str:
        value = self._clock()
        if value.tzinfo is None:
            raise RuntimeError("workspace clock must be timezone-aware")
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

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

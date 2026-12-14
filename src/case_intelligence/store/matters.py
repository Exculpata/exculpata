"""Matter identities, lifecycle, retention and complete purge on the authorized connection."""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta
from ..store import _IDENTIFIER
from ..store.media_queue import ACTIVE_MEDIA_JOB
from ..store.constraints import AUTOMATIC_DISCOVERY_PRINCIPAL
from ..store_records import (
    MatterLifecycleRecord, MatterNameConflict, MatterRecord, MatterRetentionRecord,
    PrincipalPreferenceRecord, WorkspaceProblem,
)


INCOMPLETE_PORTABLE_IMPORT = "Incomplete portable import"

_SLUG = re.compile(r"^m-[0-9a-f]{12}$")

_ANALYSIS_RESTART_MESSAGE = (
    "The review map refresh was interrupted by an application restart. "
    "Select Refresh review map to retry. Existing review decisions are unchanged."
)


class MatterStoreMixin:
    def principal_preference(self, principal_id: str) -> PrincipalPreferenceRecord:
        from ..appearance import read_preference
        return read_preference(self, principal_id)

    def set_principal_theme(self, principal_id: str, theme: str) -> PrincipalPreferenceRecord:
        from ..appearance import set_preference
        return set_preference(self, principal_id, "theme", theme)

    def set_principal_accent(self, principal_id: str, accent: str) -> PrincipalPreferenceRecord:
        from ..appearance import set_preference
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
        administrator_override: bool = False, complete_portable_import: bool = False,
    ) -> MatterRecord:
        """Rename under already validated administrator authority, if needed.

        Serialize authorization, current-name comparison, mutation, and audit
        across connections. No source or derived-work identity changes.
        """
        if not _SLUG.fullmatch(slug):
            raise KeyError(slug)
        name = self._safe_text(display_name, label="Matter name", maximum=140)
        expected = self._safe_text(expected_name, label="Previous matter name", maximum=140)
        if complete_portable_import and (administrator_override or expected != INCOMPLETE_PORTABLE_IMPORT
                                         or name.casefold() == expected.casefold()):
            raise WorkspaceProblem("Invalid portable import completion.")
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            row = self.connection.execute(
                "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
                "m.created_at,m.updated_at FROM workbench_matter m "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
                "JOIN workbench_principal p ON p.principal_id=? AND p.active=1 "
                "WHERE m.slug=? AND ml.state='active' AND (?=1 OR (m.owner_id=? "
                "AND EXISTS (SELECT 1 FROM workbench_effective_membership mm "
                "WHERE mm.matter_id=m.matter_id AND mm.principal_id=p.principal_id "
                "AND mm.role='owner' AND mm.state='active')))",
                (actor_id, slug, int(administrator_override), actor_id),
            ).fetchone()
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
            if complete_portable_import:
                self._append_audit_event_locked(
                    actor_principal_id=actor_id, session_id=session_id,
                    matter_id=matter.matter_id, request_id=request_id,
                    action="matter.portable_restore", outcome="success",
                    object_type="matter", object_id=matter.matter_id,
                )
            return self.get_active_matter(slug)

    def list_matters(self, principal_id: str) -> tuple[MatterRecord, ...]:
        principal = self._safe_text(principal_id, label="Principal identity", maximum=100)
        with self._lock:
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
        with self._lock:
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
        with self._lock:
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
        with self._lock:
            row = self.connection.execute(
                "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
                "m.created_at,m.updated_at FROM workbench_matter m "
                "JOIN workbench_effective_membership mm ON mm.matter_id=m.matter_id "
                "JOIN workbench_principal p ON p.principal_id=mm.principal_id "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
                "WHERE m.slug=? AND mm.principal_id=? AND mm.state='active' AND p.active=1 "
                "AND ml.state='active'",
                (slug, principal_id),
            ).fetchone()
        if row is None:
            raise KeyError(slug)
        return self._matter(row)

    def get_active_matter(self, slug: str) -> MatterRecord:
        if not _SLUG.fullmatch(slug):
            raise KeyError(slug)
        with self._lock:
            row = self.connection.execute(
                "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
                "m.created_at,m.updated_at FROM workbench_matter m "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
                "WHERE m.slug=? AND ml.state='active'",
                (slug,),
            ).fetchone()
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
                row = self.connection.execute(
                    "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
                    "m.created_at,m.updated_at FROM workbench_matter m "
                    "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
                    "WHERE m.matter_id=? AND ml.state='active'",
                    (matter_id,),
                ).fetchone()
            else:
                row = self.connection.execute(
                    "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
                    "m.created_at,m.updated_at FROM workbench_matter m "
                    "JOIN workbench_effective_membership mm ON mm.matter_id=m.matter_id "
                    "JOIN workbench_principal p ON p.principal_id=mm.principal_id "
                    "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
                    "WHERE m.matter_id=? AND mm.principal_id=? "
                    "AND mm.state='active' AND p.active=1 AND ml.state='active'",
                    (matter_id, principal_id),
                ).fetchone()
        if row is None:
            raise KeyError(matter_id)
        return self._matter(row)

    def matter_lifecycle(self, matter_id: str) -> MatterLifecycleRecord:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT matter_id,state,purge_id,requested_by,requested_at,finished_at,"
                "error_code,source_count,conversation_count,message_count,updated_at "
                "FROM workbench_matter_lifecycle WHERE matter_id=?",
                (matter_id,),
            ).fetchone()
        if row is None:
            raise KeyError(matter_id)
        return self._lifecycle(row)

    def matter_retention(self, matter_id: str) -> MatterRetentionRecord | None:
        if not _IDENTIFIER.fullmatch(matter_id):
            raise KeyError(matter_id)
        with self._lock:
            exists = self.connection.execute(
                "SELECT 1 FROM workbench_matter WHERE matter_id=?", (matter_id,)
            ).fetchone()
            if exists is None:
                raise KeyError(matter_id)
            row = self.connection.execute(
                "SELECT matter_id,expires_at,purge_after,scheduled_by,created_at,updated_at "
                "FROM workbench_matter_retention WHERE matter_id=?",
                (matter_id,),
            ).fetchone()
        return self._retention(row) if row is not None else None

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
        with self._lock:
            row = self.connection.execute(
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
            ).fetchone()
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
        with self._lock:
            row = self.connection.execute(
                "SELECT m.matter_id,m.slug,m.display_name,m.descriptor,m.owner_id,"
                "m.created_at,m.updated_at FROM workbench_matter m "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=m.matter_id "
                "WHERE m.slug=? "
                + owner_clause
                + "AND ml.state IN ('active','closing','purging','purge_failed')",
                parameters,
            ).fetchone()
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

        queries = {
            "ingestion": (
                "workbench_ingest_job",
                "state IN ('queued','running')",
            ),
            "answers": (
                "workbench_answer_job",
                "state IN ('queued','running')",
            ),
            "research": (
                "workbench_research_job",
                "state IN ('queued','running')",
            ),
            "reports": (
                "workbench_report_compilation_job",
                "state IN ('queued','running')",
            ),
            "reviews": (
                "workbench_review_run",
                "state IN ('queued','running')",
            ),
            "uploads": (
                "workbench_upload_item",
                "state IN ('pending','uploading','uploaded')",
            ),
            "media": (
                "workbench_media_job",
                ACTIVE_MEDIA_JOB,
            ),
            "overviews": (
                "workbench_media_summary",
                "state IN ('queued','running','stale')",
            ),
            "analysis": (
                "workbench_analysis_run",
                "state='running'",
            ),
        }
        return {
            name: int(
                self.connection.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE matter_id=? AND {predicate}",
                    (matter_id,),
                ).fetchone()[0]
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
            exists = self.connection.execute(
                "SELECT 1 FROM workbench_matter WHERE matter_id=?", (matter_id,)
            ).fetchone()
            if exists is None:
                raise KeyError(matter_id)
            conversations = int(
                self.connection.execute(
                    "SELECT COUNT(*) FROM workbench_conversation WHERE matter_id=?",
                    (matter_id,),
                ).fetchone()[0]
            )
            messages = int(
                self.connection.execute(
                    "SELECT COUNT(*) FROM workbench_message msg "
                    "JOIN workbench_conversation c ON c.conversation_id=msg.conversation_id "
                    "WHERE c.matter_id=?",
                    (matter_id,),
                ).fetchone()[0]
            )
            notebook_items = int(
                self.connection.execute(
                    "SELECT COUNT(*) FROM workbench_notebook_item WHERE matter_id=?",
                    (matter_id,),
                ).fetchone()[0]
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

    def recover_running_analysis_runs(self) -> int:
        """Make abandoned synchronous review-map work retryable on startup."""

        now = self._now()
        with self._lock, self.connection:
            return self.connection.execute(
                "UPDATE workbench_analysis_run SET state='failed',message=?,finished_at=? "
                "WHERE state='running' AND matter_id IN (SELECT matter_id FROM workbench_matter_lifecycle WHERE state='active')",
                (_ANALYSIS_RESTART_MESSAGE, now),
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

    def _authorize_automatic_discovery(self, matter_id: str, actor_id: str, *, create: bool = True) -> None:
        """Allow only the inactive system principal, and only on an active matter.

        create=False (reads) never writes: before first use there is no principal
        row, hence no grant to refuse, and the read may proceed.
        """

        if actor_id != AUTOMATIC_DISCOVERY_PRINCIPAL:
            raise KeyError(matter_id)
        row = self.connection.execute(
            "SELECT 1 FROM workbench_matter_lifecycle WHERE matter_id=? AND state='active'",
            (matter_id,),
        ).fetchone()
        if row is None:
            raise KeyError(matter_id)
        # Never trust the identifier alone: a pre-existing row must be exactly the
        # inactive internal principal and must hold no matter access.
        lookup = "SELECT provider,provider_subject,active FROM workbench_principal WHERE principal_id=?"
        principal = self.connection.execute(lookup, (AUTOMATIC_DISCOVERY_PRINCIPAL,)).fetchone()
        if principal is None and not create:
            return
        if principal is None:
            # Created on first use only, so later authorizations (including the
            # read-only readiness poll) execute nothing but SELECTs. Inactive, so it
            # can never sign in or hold membership.
            self.connection.execute(
                "INSERT OR IGNORE INTO workbench_principal(principal_id,provider,provider_subject,"
                "display_name,login_name,active,created_at,last_seen_at) VALUES (?,?,?,?,?,0,?,?)",
                (AUTOMATIC_DISCOVERY_PRINCIPAL, "system", "automatic-discovery", "Automatic discovery",
                 "automatic-discovery", "1970-01-01T00:00:00Z", "1970-01-01T00:00:00Z"),
            )
            principal = self.connection.execute(lookup, (AUTOMATIC_DISCOVERY_PRINCIPAL,)).fetchone()
        # Check raw grants: the effective-membership view hides inactive
        # principals, which is exactly what this one is.
        member = self.connection.execute(
            "SELECT 1 FROM workbench_matter_membership WHERE principal_id=? "
            "UNION ALL SELECT 1 FROM workbench_team_group_member WHERE principal_id=? LIMIT 1",
            (AUTOMATIC_DISCOVERY_PRINCIPAL, AUTOMATIC_DISCOVERY_PRINCIPAL),
        ).fetchone()
        if principal is None or tuple(principal) != ("system", "automatic-discovery", 0) or member:
            raise KeyError(matter_id)

    def complete_matter_purge(
        self, matter_id: str, purge_id: str
    ) -> MatterLifecycleRecord:
        now = self._now()
        with self._lock, self.connection, self.case_lifecycle.purge_cleanup(matter_id, purge_id):
            self.connection.execute("BEGIN IMMEDIATE")
            self.case_lifecycle.validate_purge(matter_id, purge_id)
            lifecycle = self.connection.execute(
                "SELECT state FROM workbench_matter_lifecycle "
                "WHERE matter_id=? AND purge_id=?",
                (matter_id, purge_id),
            ).fetchone()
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
            self.connection.execute('DELETE FROM workbench_discovery_index_value WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_discovery_index_load_row WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_discovery_index_item WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_discovery_index_state WHERE matter_id=?', (matter_id,))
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
            self.connection.execute('DELETE FROM workbench_review_sweep WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_trial_review WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_discovery_view WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_discovery_code_event WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_discovery_code WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_discovery_identifier WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_discovery_dat_record WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_discovery_opt_page WHERE matter_id=?', (matter_id,))
            self.connection.execute('DELETE FROM workbench_discovery_production WHERE matter_id=?', (matter_id,))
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
            self.connection.execute("DELETE FROM workbench_matter_model_grant WHERE matter_id=?", (matter_id,))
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
            from ..case_oidc import purge_records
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
                    self.connection.execute(
                        f'SELECT COUNT(*) FROM "{table}" WHERE matter_id=?',
                        (matter_id,),
                    ).fetchone()[0]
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

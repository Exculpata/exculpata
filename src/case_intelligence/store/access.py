"""Access operations using the caller’s workspace connection and lock."""
from __future__ import annotations

from case_intelligence.legacy_names import LEGACY_STEM
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager, nullcontext
from typing import Iterator, Mapping
from . import _IDENTIFIER
from ..store_records import (
    AuditEventRecord,
    MatterActivityRecord,
    MatterMembershipRecord,
    PrincipalRecord,
    SessionRecord,
    SourceCatalogRecord,
    WorkspaceProblem,
)
from .constraints import (
    AUTOMATIC_DISCOVERY_PRINCIPAL,
    MATTER_ACTIVITY_KINDS,
)


_AUDIT_DETAIL_STATES = {
    "active",
    "attention",
    "archived",
    "cancelled",
    "complete",
    "completed",
    "deleted",
    "draft",
    "empty",
    "failed",
    "final",
    "flagged",
    "included",
    "excluded",
    "not_applicable",
    "open",
    "partial",
    "pending",
    "preparing",
    "purge_failed",
    "purging",
    "queued",
    "ready",
    "review",
    "reviewed",
    "suggested",
    "confirmed",
    "disputed",
    "needs_review",
    "dismissed",
    "revoked",
    "running",
    "succeeded",
    "scheduled",
    "unreviewed",
    "uploaded",
    "withheld",
}

_AUDIT_NAME = re.compile(r"^[a-z][a-z0-9_.-]{2,80}$")

_PRINCIPAL_ID = re.compile(r"^[a-z][a-z0-9-]{7,99}$")

_PRINCIPAL_PROVIDER = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")

class AccessStoreMixin:
    @contextmanager
    def _member_write(self, matter_id: str, actor_id: str) -> Iterator[str]:
        """Reserve the writer before reading membership on the same connection."""
        with self._lock:
            if self.connection.in_transaction:
                raise RuntimeError("Member write requires its own transaction.")
            with self.connection:
                self.connection.execute("BEGIN IMMEDIATE")
                yield self.membership(matter_id, actor_id).principal_id

    def upsert_principal(
        self,
        provider: str,
        provider_subject: str,
        display_name: str,
        login_name: str,
        *,
        preferred_principal_id: str | None = None,
    ) -> PrincipalRecord:
        provider_value = self._safe_text(provider, label="Identity provider", maximum=64)
        if not _PRINCIPAL_PROVIDER.fullmatch(provider_value) or provider_value == "system":
            # "system" is reserved for internal, never-signed-in principals.
            raise WorkspaceProblem("Identity provider is invalid.")
        subject = self._safe_text(
            provider_subject, label="Provider subject", maximum=512
        )
        name = self._safe_text(display_name, label="Display name", maximum=160)
        login = self._safe_text(login_name, label="Login name", maximum=255)
        now = self._now()
        with self._lock, self.connection:
            row = self.connection.execute(
                "SELECT principal_id,provider,provider_subject,display_name,login_name,"
                "active,created_at,last_seen_at FROM workbench_principal "
                "WHERE provider=? AND provider_subject=?",
                (provider_value, subject),
            ).fetchone()
            if row is None:
                principal_id = preferred_principal_id or f"principal-{uuid.uuid4().hex}"
                if not _PRINCIPAL_ID.fullmatch(principal_id) or principal_id == AUTOMATIC_DISCOVERY_PRINCIPAL:
                    raise WorkspaceProblem("Principal identity is invalid.")
                self.connection.execute(
                    "INSERT INTO workbench_principal("
                    "principal_id,provider,provider_subject,display_name,login_name,"
                    "active,created_at,last_seen_at) VALUES (?,?,?,?,?,1,?,?)",
                    (principal_id, provider_value, subject, name, login, now, now),
                )
            else:
                principal_id = row["principal_id"]
                self.connection.execute(
                    "UPDATE workbench_principal SET display_name=?,login_name=?,last_seen_at=? "
                    "WHERE principal_id=?",
                    (name, login, now, principal_id),
                )
            current = self.connection.execute(
                "SELECT principal_id,provider,provider_subject,display_name,login_name,"
                "active,created_at,last_seen_at FROM workbench_principal WHERE principal_id=?",
                (principal_id,),
            ).fetchone()
        if current is None:
            raise RuntimeError("principal upsert did not persist")
        return self._principal(current)

    def refresh_principal_display_name(
        self, provider: str, provider_subject: str, display_name: str, *,
        expected_display_name: str | None = None,
    ) -> None:
        """Refresh an existing identity without recording a sign-in or enabling it."""
        provider_value = self._safe_text(provider, label="Identity provider", maximum=64)
        if not _PRINCIPAL_PROVIDER.fullmatch(provider_value) or provider_value == "system":
            # "system" is reserved for internal, never-signed-in principals.
            raise WorkspaceProblem("Identity provider is invalid.")
        subject = self._safe_text(provider_subject, label="Provider subject", maximum=512)
        name = self._safe_text(display_name, label="Display name", maximum=160)
        values = (name, provider_value, subject)
        condition = ""
        if expected_display_name is not None:
            expected = self._safe_text(expected_display_name, label="Expected display name", maximum=160)
            condition = " AND display_name=?"
            values = (*values, expected)
        with self._lock, self.connection:
            self.connection.execute(
                "UPDATE workbench_principal SET display_name=? "
                "WHERE provider=? AND provider_subject=?" + condition,
                values,
            )

    def get_principal(self, principal_id: str) -> PrincipalRecord:
        if not _PRINCIPAL_ID.fullmatch(principal_id):
            raise KeyError(principal_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT principal_id,provider,provider_subject,display_name,login_name,"
                "active,created_at,last_seen_at FROM workbench_principal WHERE principal_id=?",
                (principal_id,),
            ).fetchone()
        if row is None:
            raise KeyError(principal_id)
        return self._principal(row)

    def active_principals(self) -> tuple[PrincipalRecord, ...]:
        with self._lock:
            rows = self._rows(
                "SELECT principal_id,provider,provider_subject,display_name,login_name,"
                "active,created_at,last_seen_at FROM workbench_principal "
                "WHERE active=1 ORDER BY display_name,principal_id"
            )
        return tuple(self._principal(row) for row in rows)

    def record_matter_activity(
        self,
        matter_id: str,
        principal_id: str,
        activity_kind: str,
        object_id: str,
        *,
        locator: int = 0,
    ) -> MatterActivityRecord:
        """Remember a safe per-user resume target without retaining case content."""

        kind = (activity_kind or "").strip().casefold()
        if kind not in MATTER_ACTIVITY_KINDS:
            raise WorkspaceProblem("That review activity type is unavailable.")
        object_value = self._safe_text(
            object_id,
            label="Review activity object",
            maximum=100,
        )
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,99}", object_value):
            raise WorkspaceProblem("That review activity target is unavailable.")
        if isinstance(locator, bool) or not isinstance(locator, int) or not 0 <= locator <= 43_200_000:
            raise WorkspaceProblem("That review position is unavailable.")
        now = self._now()
        activity_id = f"matter-activity-{uuid.uuid4().hex}"
        with self._member_write(matter_id, principal_id) as actor:
            self.connection.execute(
                "INSERT INTO workbench_matter_activity("
                "activity_id,matter_id,principal_id,activity_kind,object_id,locator,"
                "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(matter_id,principal_id,activity_kind,object_id) DO UPDATE SET "
                "locator=excluded.locator,updated_at=excluded.updated_at",
                (
                    activity_id,
                    matter_id,
                    actor,
                    kind,
                    object_value,
                    locator,
                    now,
                    now,
                ),
            )
            row = self.connection.execute(
                "SELECT * FROM workbench_matter_activity WHERE matter_id=? "
                "AND principal_id=? AND activity_kind=? AND object_id=?",
                (matter_id, actor, kind, object_value),
            ).fetchone()
        if row is None:
            raise RuntimeError("review activity did not persist")
        return self._matter_activity(row)

    def recent_matter_activities(
        self, matter_id: str, principal_id: str, *, limit: int = 12
    ) -> tuple[MatterActivityRecord, ...]:
        actor = self.membership(matter_id, principal_id).principal_id
        bounded = min(max(int(limit), 1), 40)
        with self._lock:
            rows = self._rows(
                "SELECT * FROM workbench_matter_activity WHERE matter_id=? "
                "AND principal_id=? ORDER BY updated_at DESC,activity_id DESC LIMIT ?",
                (matter_id, actor, bounded),
            )
        return tuple(self._matter_activity(row) for row in rows)

    def remove_matter_activity_object(
        self, matter_id: str, activity_kind: str, object_id: str
    ) -> None:
        kind = (activity_kind or "").strip().casefold()
        if kind not in MATTER_ACTIVITY_KINDS:
            raise ValueError("invalid review activity type")
        with self._lock, self.connection:
            self.connection.execute(
                "DELETE FROM workbench_matter_activity WHERE matter_id=? "
                "AND activity_kind=? AND object_id=?",
                (matter_id, kind, object_id),
            )

    def create_session(
        self,
        principal_id: str,
        token_digest: str,
        auth_method: str,
        idle_expires_at: str,
        absolute_expires_at: str,
        application_roles: frozenset[str] = frozenset(),
        *, binding_digest: str | None = None,
    ) -> SessionRecord:
        principal = self.get_principal(principal_id)
        if not principal.active:
            raise WorkspaceProblem("This identity is not active.")
        if not re.fullmatch(r"[0-9a-f]{64}", token_digest):
            raise ValueError("invalid session token digest")
        method = self._safe_text(auth_method, label="Authentication method", maximum=64)
        if binding_digest is not None and (method != 'local' or not re.fullmatch(r'[0-9a-f]{64}', binding_digest)):
            raise ValueError('invalid lifecycle session binding')
        if not _PRINCIPAL_PROVIDER.fullmatch(method):
            raise ValueError("invalid authentication method")
        if not isinstance(application_roles, frozenset) or not application_roles.issubset(
            {"administrator"}
        ):
            raise ValueError("invalid session application roles")
        encoded_roles = json.dumps(sorted(application_roles), separators=(",", ":"))
        now = self._now()
        session_id = f"session-{uuid.uuid4().hex}"
        with self._lock, self.connection:
            self.connection.execute(
                "INSERT INTO workbench_session("
                "session_id,token_digest,principal_id,auth_method,application_roles,created_at,last_seen_at,"
                "idle_expires_at,absolute_expires_at,revoked_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,NULL)",
                (
                    session_id,
                    token_digest,
                    principal_id,
                    method,
                    encoded_roles,
                    now,
                    now,
                    idle_expires_at,
                    absolute_expires_at,
                ),
            )
            if binding_digest is not None:
                self.connection.execute('INSERT INTO workbench_case_session_binding VALUES (?,?)',
                                        (session_id, binding_digest))
            row = self.connection.execute(
                "SELECT session_id,token_digest,principal_id,auth_method,application_roles,created_at,last_seen_at,"
                "idle_expires_at,absolute_expires_at,revoked_at FROM workbench_session "
                "WHERE session_id=?",
                (session_id,),
            ).fetchone()
        if row is None:
            raise RuntimeError("session creation did not persist")
        return self._session(row)

    def resolve_session(
        self, token_digest: str, *, now: str, next_idle_expires_at: str, read_only: bool = False
    ) -> tuple[SessionRecord, PrincipalRecord] | None:
        if not re.fullmatch(r"[0-9a-f]{64}", token_digest):
            return None
        # Read-only authority checks may run inside a caller-owned transaction.
        # They must neither touch session state nor commit/roll back that unit.
        with self._lock, (nullcontext() if read_only else self.connection):
            row = self.connection.execute(
                "SELECT s.session_id,s.token_digest,s.principal_id,s.auth_method,s.application_roles,s.created_at,"
                "s.last_seen_at,s.idle_expires_at,s.absolute_expires_at,s.revoked_at,"
                "p.provider,p.provider_subject,p.display_name,p.login_name,p.active,"
                "p.created_at AS principal_created_at,p.last_seen_at AS principal_last_seen_at "
                "FROM workbench_session s JOIN workbench_principal p "
                "ON p.principal_id=s.principal_id WHERE s.token_digest=?",
                (token_digest,),
            ).fetchone()
            if row is None or row["revoked_at"] is not None or not row["active"]:
                return None
            if row["idle_expires_at"] <= now or row["absolute_expires_at"] <= now:
                if not read_only:
                    self.connection.execute(
                        "UPDATE workbench_session SET revoked_at=? "
                        "WHERE session_id=? AND revoked_at IS NULL",
                        (now, row["session_id"]),
                    )
                return None
            idle = min(next_idle_expires_at, row["absolute_expires_at"])
            if not read_only:
                self.connection.execute(
                    "UPDATE workbench_session SET last_seen_at=?,idle_expires_at=? "
                    "WHERE session_id=? AND revoked_at IS NULL",
                    (now, idle, row["session_id"]),
                )
            session_row = self.connection.execute(
                "SELECT session_id,token_digest,principal_id,auth_method,application_roles,created_at,last_seen_at,"
                "idle_expires_at,absolute_expires_at,revoked_at FROM workbench_session "
                "WHERE session_id=?",
                (row["session_id"],),
            ).fetchone()
            principal_row = self.connection.execute(
                "SELECT principal_id,provider,provider_subject,display_name,login_name,"
                "active,created_at,last_seen_at FROM workbench_principal WHERE principal_id=?",
                (row["principal_id"],),
            ).fetchone()
        if session_row is None or principal_row is None:
            return None
        return self._session(session_row), self._principal(principal_row)

    def revoke_session(self, session_id: str) -> bool:
        if not _IDENTIFIER.fullmatch(session_id):
            return False
        now = self._now()
        with self._lock, self.connection:
            changed = self.connection.execute(
                "UPDATE workbench_session SET revoked_at=? "
                "WHERE session_id=? AND revoked_at IS NULL",
                (now, session_id),
            ).rowcount
        return changed == 1

    def session_by_id(self, session_id: str) -> SessionRecord:
        if not _IDENTIFIER.fullmatch(session_id):
            raise KeyError(session_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT session_id,token_digest,principal_id,auth_method,application_roles,created_at,last_seen_at,"
                "idle_expires_at,absolute_expires_at,revoked_at FROM workbench_session "
                "WHERE session_id=?",
                (session_id,),
            ).fetchone()
        if row is None:
            raise KeyError(session_id)
        return self._session(row)

    def create_oidc_transaction(
        self,
        state_digest: str,
        next_path: str,
        expires_at: str,
    ) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", state_digest):
            raise ValueError("invalid OIDC state digest")
        destination = self._safe_text(
            next_path,
            label="Post-login destination",
            maximum=2_048,
        )
        if not destination.startswith("/") or destination.startswith("//"):
            raise ValueError("invalid post-login destination")
        now = self._now()
        with self._lock, self.connection:
            self.connection.execute(
                "DELETE FROM workbench_oidc_transaction "
                "WHERE expires_at<=? OR consumed_at IS NOT NULL",
                (now,),
            )
            self.connection.execute(
                "INSERT INTO workbench_oidc_transaction("
                "state_digest,next_path,created_at,expires_at,consumed_at) "
                "VALUES (?,?,?,?,NULL)",
                (state_digest, destination, now, expires_at),
            )

    def consume_oidc_transaction(self, state_digest: str, *, now: str) -> str | None:
        """Atomically consume one unexpired authorization transaction."""

        if not re.fullmatch(r"[0-9a-f]{64}", state_digest):
            return None
        with self._lock, self.connection:
            row = self.connection.execute(
                "SELECT next_path,expires_at,consumed_at "
                "FROM workbench_oidc_transaction WHERE state_digest=?",
                (state_digest,),
            ).fetchone()
            if (
                row is None
                or row["consumed_at"] is not None
                or row["expires_at"] <= now
            ):
                return None
            changed = self.connection.execute(
                "UPDATE workbench_oidc_transaction SET consumed_at=? "
                "WHERE state_digest=? AND consumed_at IS NULL AND expires_at>?",
                (now, state_digest, now),
            ).rowcount
        return row["next_path"] if changed == 1 else None

    def cancel_oidc_transaction(self, state_digest: str) -> str | None:
        """Cancel browser state without taking a consumed callback's pending request."""
        if not re.fullmatch(r"[0-9a-f]{64}", state_digest):
            return None
        with self._lock, self.connection:
            row = self.connection.execute(
                "SELECT next_path FROM workbench_oidc_transaction WHERE state_digest=?",
                (state_digest,),
            ).fetchone()
            self.connection.execute(
                "DELETE FROM workbench_oidc_transaction WHERE state_digest=? "
                "AND (consumed_at IS NULL OR NOT EXISTS "
                "(SELECT 1 FROM workbench_case_oidc_request WHERE state_digest=?))",
                (state_digest, state_digest),
            )
        return row["next_path"] if row else None

    def team_groups(self) -> tuple[dict, ...]:
        with self._lock:
            return tuple(dict(row) for row in self._rows(
                "SELECT g.*,count(m.principal_id) AS member_count "
                "FROM workbench_team_group g LEFT JOIN workbench_team_group_member m "
                "ON m.group_id=g.group_id GROUP BY g.group_id ORDER BY g.name,g.group_id"
            ))

    def team_group_members(self, group_id: str) -> tuple[PrincipalRecord, ...]:
        with self._lock:
            rows = self._rows(
                "SELECT p.* FROM workbench_principal p JOIN workbench_team_group_member m "
                "ON m.principal_id=p.principal_id WHERE m.group_id=? ORDER BY p.display_name,p.principal_id",
                (group_id,),
            )
        return tuple(self._principal(row) for row in rows)

    def matter_group_grants(self, matter_id: str) -> tuple[dict, ...]:
        with self._lock:
            return tuple(dict(row) for row in self._rows(
                "SELECT g.group_id,g.name,mg.granted_by,mg.created_at "
                "FROM workbench_matter_group_grant mg JOIN workbench_team_group g "
                "ON g.group_id=mg.group_id WHERE mg.matter_id=? ORDER BY g.name,g.group_id",
                (matter_id,),
            ))

    def access_reasons(self, matter_id: str, principal_id: str) -> tuple[str, ...]:
        with self._lock:
            self.membership(matter_id, principal_id)
            direct = self.connection.execute(
                "SELECT role FROM workbench_matter_membership WHERE matter_id=? "
                "AND principal_id=? AND state='active'", (matter_id, principal_id),
            ).fetchone()
            groups = self._rows(
                "SELECT g.name FROM workbench_team_group g "
                "JOIN workbench_matter_group_grant mg ON mg.group_id=g.group_id "
                "JOIN workbench_team_group_member gm ON gm.group_id=g.group_id "
                "WHERE mg.matter_id=? AND gm.principal_id=? ORDER BY g.name,g.group_id",
                (matter_id, principal_id),
            )
            return (("Owner" if direct["role"] == "owner" else "Direct member",) if direct else ()) + tuple(
                f"Group: {row['name']}" for row in groups
            )

    def _team_actor(self, actor_id: str, administrator_override: bool) -> None:
        # The authenticated service supplies administrator authority, just as
        # for direct grants. A system role itself grants no matter membership.
        actor = self.get_principal(actor_id)
        if not (administrator_override and actor.active and
                self.principal_enabled(actor.provider, actor.provider_subject)):
            raise WorkspaceProblem("Administrator access is required to manage reusable groups.")

    def create_team_group(self, name: str, actor_id: str, *, administrator_override: bool = False,
                          session_id: str | None = None, request_id: str = "team-group") -> str:
        name = self._safe_text(name, label="Group name", maximum=100)
        group_id = f"group-{uuid.uuid4().hex}"
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self._team_actor(actor_id, administrator_override)
            try:
                self.connection.execute(
                    "INSERT INTO workbench_team_group VALUES (?,?,?,?)",
                    (group_id, name, actor_id, self._now()),
                )
            except sqlite3.IntegrityError as exc:
                raise WorkspaceProblem("Choose a unique group name.") from exc
            self._append_audit_event_locked(
                actor_principal_id=actor_id, session_id=session_id, matter_id=None,
                request_id=request_id, action="team_group.create", outcome="success",
                object_type="team_group", object_id=group_id,
            )
        return group_id

    def set_team_group_member(self, group_id: str, principal_id: str, actor_id: str, *,
                              present: bool, administrator_override: bool = False,
                              session_id: str | None = None, request_id: str = "team-group") -> None:
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self._team_actor(actor_id, administrator_override)
            if self.connection.execute("SELECT 1 FROM workbench_team_group WHERE group_id=?", (group_id,)).fetchone() is None:
                raise KeyError(group_id)
            target = self.get_principal(principal_id)
            if present:
                if not target.active or not self.principal_enabled(target.provider, target.provider_subject):
                    raise WorkspaceProblem("That identity is not active.")
                changed = self.connection.execute(
                    "INSERT OR IGNORE INTO workbench_team_group_member VALUES (?,?,?,?)",
                    (group_id, principal_id, actor_id, self._now()),
                ).rowcount
            else:
                changed = self.connection.execute(
                    "DELETE FROM workbench_team_group_member WHERE group_id=? AND principal_id=?",
                    (group_id, principal_id),
                ).rowcount
            if changed:
                self._append_audit_event_locked(
                    actor_principal_id=actor_id, session_id=session_id, matter_id=None,
                    request_id=request_id, action="team_group.member_add" if present else "team_group.member_remove",
                    outcome="success", object_type="team_group", object_id=group_id,
                    details={"principal_id": principal_id},
                )

    def set_matter_group_grant(self, matter_id: str, group_id: str, actor_id: str, *,
                               present: bool, administrator_override: bool = False,
                               session_id: str | None = None, request_id: str = "team-group") -> None:
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            if administrator_override:
                self._team_actor(actor_id, True)
            elif self.membership(matter_id, actor_id).role != "owner":
                raise WorkspaceProblem("Only a matter owner can change the case team.")
            if self.connection.execute("SELECT 1 FROM workbench_matter_lifecycle WHERE matter_id=? AND state='active'", (matter_id,)).fetchone() is None:
                raise KeyError(matter_id)
            if self.connection.execute("SELECT 1 FROM workbench_team_group WHERE group_id=?", (group_id,)).fetchone() is None:
                raise KeyError(group_id)
            if present:
                changed = self.connection.execute(
                    "INSERT OR IGNORE INTO workbench_matter_group_grant VALUES (?,?,?,?)",
                    (matter_id, group_id, actor_id, self._now()),
                ).rowcount
            else:
                changed = self.connection.execute(
                    "DELETE FROM workbench_matter_group_grant WHERE matter_id=? AND group_id=?", (matter_id, group_id),
                ).rowcount
            if changed:
                self._append_audit_event_locked(
                    actor_principal_id=actor_id, session_id=session_id, matter_id=matter_id,
                    request_id=request_id, action="membership.group_add" if present else "membership.group_remove",
                    outcome="success", object_type="team_group", object_id=group_id,
                )

    def membership(self, matter_id: str, principal_id: str) -> MatterMembershipRecord:
        with self._lock:
            row = self.connection.execute(
                "SELECT mm.matter_id,mm.principal_id,mm.role,mm.state,mm.granted_by,"
                "mm.created_at,mm.updated_at,mm.revoked_at,p.display_name,p.login_name "
                "FROM workbench_effective_membership mm JOIN workbench_principal p "
                "ON p.principal_id=mm.principal_id "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=mm.matter_id "
                "WHERE mm.matter_id=? AND mm.principal_id=? AND mm.state='active' "
                "AND p.active=1 AND ml.state='active'",
                (matter_id, principal_id),
            ).fetchone()
        if row is None:
            raise KeyError(matter_id)
        return self._membership(row)

    def _authorize_export_read(
        self,
        matter_id: str,
        actor_id: str,
        *,
        administrator_override: bool = False,
    ) -> None:
        """Validate a matter-scoped export reader without impersonating its owner."""

        if not administrator_override:
            try:
                self.membership(matter_id, actor_id)
                return
            except KeyError:
                actor = self._safe_text(
                    actor_id, label="Actor identity", maximum=100
                )
                with self._lock:
                    row = self.connection.execute(
                        "SELECT 1 FROM workbench_matter matter "
                        "JOIN workbench_matter_lifecycle lifecycle "
                        "ON lifecycle.matter_id=matter.matter_id "
                        "JOIN workbench_principal principal "
                        "ON principal.principal_id=matter.owner_id "
                        "WHERE matter.matter_id=? AND matter.owner_id=? "
                        f"AND principal.active=1 AND {LEGACY_STEM}_principal_enabled(principal.provider,principal.provider_subject)=1 "
                        "AND lifecycle.state='purge_failed'",
                        (matter_id, actor),
                    ).fetchone()
                if row is None:
                    raise
                return
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        principal = self.get_principal(actor)
        if not principal.active or not self.principal_enabled(principal.provider, principal.provider_subject):
            raise KeyError(matter_id)
        with self._lock:
            row = self.connection.execute(
                "SELECT 1 FROM workbench_matter matter "
                "JOIN workbench_matter_lifecycle lifecycle "
                "ON lifecycle.matter_id=matter.matter_id "
                "WHERE matter.matter_id=? AND lifecycle.state<>'deleted'",
                (matter_id,),
            ).fetchone()
        if row is None:
            raise KeyError(matter_id)

    def source_catalog_for_export(
        self,
        matter_id: str,
        actor_id: str,
        *,
        administrator_override: bool = False,
    ) -> tuple[SourceCatalogRecord, ...]:
        """Read the durable inventory without reconciling a closing matter."""

        self._authorize_export_read(
            matter_id,
            actor_id,
            administrator_override=administrator_override,
        )
        with self._lock:
            rows = self._rows(
                "SELECT c.*,COALESCE(o.collection_id,'') AS collection_id,"
                "COALESCE(sc.name,'Unfiled') AS collection_name,"
                "COALESCE(o.review_state,'unreviewed') AS review_state,COALESCE(o.source_role,'unclassified') AS source_role,"
                "COALESCE(o.added_at,c.cataloged_at) AS added_at "
                "FROM workbench_source_catalog c "
                "LEFT JOIN workbench_source_organization o "
                "ON o.matter_id=c.matter_id AND o.document_id=c.document_id "
                "LEFT JOIN workbench_source_collection sc "
                "ON sc.matter_id=o.matter_id AND sc.collection_id=o.collection_id "
                "WHERE c.matter_id=? ORDER BY c.cataloged_at,c.document_id",
                (matter_id,),
            )
        return tuple(self._source_catalog(row) for row in rows)

    def members(self, matter_id: str) -> tuple[MatterMembershipRecord, ...]:
        with self._lock:
            rows = self._rows(
                "SELECT mm.matter_id,mm.principal_id,mm.role,mm.state,mm.granted_by,"
                "mm.created_at,mm.updated_at,mm.revoked_at,p.display_name,p.login_name "
                "FROM workbench_effective_membership mm JOIN workbench_principal p "
                "ON p.principal_id=mm.principal_id "
                "JOIN workbench_matter_lifecycle ml ON ml.matter_id=mm.matter_id "
                "WHERE mm.matter_id=? AND mm.state='active' AND p.active=1 "
                "AND ml.state='active' "
                "ORDER BY CASE mm.role WHEN 'owner' THEN 0 ELSE 1 END,p.display_name,p.principal_id",
                (matter_id,),
            )
        return tuple(self._membership(row) for row in rows)

    def direct_members(self, matter_id: str) -> tuple[MatterMembershipRecord, ...]:
        """Retained direct grants, including disabled people, for grant management."""
        with self._lock:
            rows = self._rows(
                "SELECT mm.matter_id,mm.principal_id,mm.role,mm.state,mm.granted_by,"
                "mm.created_at,mm.updated_at,mm.revoked_at,p.display_name,p.login_name "
                "FROM workbench_matter_membership mm JOIN workbench_principal p "
                "ON p.principal_id=mm.principal_id WHERE mm.matter_id=? AND mm.state='active' "
                "ORDER BY p.display_name,p.principal_id", (matter_id,),
            )
        return tuple(self._membership(row) for row in rows)

    def add_member(
        self,
        matter_id: str,
        target_principal_id: str,
        granted_by: str,
        *,
        administrator_override: bool = False,
    ) -> MatterMembershipRecord:
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            if administrator_override:
                grantor_principal = self.get_principal(granted_by)
                if not grantor_principal.active:
                    raise WorkspaceProblem("The administrator identity is not active.")
            else:
                grantor = self.membership(matter_id, granted_by)
                if grantor.role != "owner":
                    raise WorkspaceProblem("Only a matter owner can change the case team.")
            target = self.get_principal(target_principal_id)
            if not target.active or not self.principal_enabled(target.provider, target.provider_subject):
                raise WorkspaceProblem("That identity is not active.")
            now = self._now()
            existing = self.connection.execute(
                "SELECT role FROM workbench_matter_membership "
                "WHERE matter_id=? AND principal_id=?",
                (matter_id, target_principal_id),
            ).fetchone()
            if existing is not None and existing["role"] == "owner":
                return self.membership(matter_id, target_principal_id)
            self.connection.execute(
                "INSERT INTO workbench_matter_membership("
                "matter_id,principal_id,role,state,granted_by,created_at,updated_at,revoked_at) "
                "VALUES (?,?,'member','active',?,?,?,NULL) "
                "ON CONFLICT(matter_id,principal_id) DO UPDATE SET "
                "role='member',state='active',granted_by=excluded.granted_by,"
                "updated_at=excluded.updated_at,revoked_at=NULL",
                (matter_id, target_principal_id, granted_by, now, now),
            )
            return self.membership(matter_id, target_principal_id)

    def revoke_member(
        self,
        matter_id: str,
        target_principal_id: str,
        revoked_by: str,
        *,
        administrator_override: bool = False,
    ) -> None:
        with self._lock, self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            if administrator_override:
                grantor_principal = self.get_principal(revoked_by)
                if not grantor_principal.active:
                    raise WorkspaceProblem("The administrator identity is not active.")
            else:
                grantor = self.membership(matter_id, revoked_by)
                if grantor.role != "owner":
                    raise WorkspaceProblem("Only a matter owner can change the case team.")
            target = self.connection.execute(
                "SELECT role FROM workbench_matter_membership WHERE matter_id=? AND principal_id=? AND state='active'",
                (matter_id, target_principal_id),
            ).fetchone()
            if target is None:
                raise KeyError(target_principal_id)
            if target["role"] == "owner":
                raise WorkspaceProblem("The matter owner cannot be removed.")
            now = self._now()
            changed = self.connection.execute(
                "UPDATE workbench_matter_membership SET state='revoked',updated_at=?,revoked_at=? "
                "WHERE matter_id=? AND principal_id=? AND state='active' AND role='member'",
                (now, now, matter_id, target_principal_id),
            ).rowcount
            if changed != 1:
                raise KeyError(target_principal_id)

    @staticmethod
    def _audit_details(details: Mapping[str, object] | None) -> str:
        normalized: dict[str, object] = {}
        for key, value in dict(details or {}).items():
            if key in {
                "count",
                "result_count",
                "source_count",
                "unit_count",
                "section_count",
            }:
                if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 1_000_000:
                    raise ValueError("invalid audit count")
            elif key in {"created", "capped"}:
                if not isinstance(value, bool):
                    raise ValueError("invalid audit flag")
            elif key == "type":
                if value not in {"notebook", "finding", "media_clip", "answer", "manual"}:
                    raise ValueError("invalid audit material type")
            elif key == "principal_id":
                if not isinstance(value, str) or not _PRINCIPAL_ID.fullmatch(value):
                    raise ValueError("invalid audit principal")
            elif key == "role":
                if value not in {"owner", "member", "administrator"}:
                    raise ValueError("invalid audit role")
            elif key in {"old_state", "new_state"}:
                if value not in {"unreviewed", "reviewed", "dismissed"}:
                    raise ValueError("invalid audit review state")
            elif key == "state":
                if value not in _AUDIT_DETAIL_STATES:
                    raise ValueError("invalid audit state")
            elif key == "auth_method":
                if value not in {"preview", "test", "local", "oidc", "spnego"}:
                    raise ValueError("invalid audit authentication method")
            elif key == "format":
                if value not in {
                    "markdown", "docx", "csv", "zip", "txt", "srt", "vtt",
                    "json", "mp4", "wav",
                }:
                    raise ValueError("invalid audit export format")
            elif key == "kind":
                if value not in {
                    "answer", "conversation", "matter", "notebook", "notebook_item",
                    "transcript", "transcript_summary", "media_clip", "intake_receipt",
                }:
                    raise ValueError("invalid audit export kind")
            else:
                raise ValueError("unsupported audit metadata")
            normalized[key] = value
        return json.dumps(normalized, ensure_ascii=True, separators=(",", ":"), sort_keys=True)

    def append_audit_event(
        self,
        *,
        actor_principal_id: str | None,
        session_id: str | None,
        matter_id: str | None,
        request_id: str,
        action: str,
        outcome: str,
        object_type: str | None = None,
        object_id: str | None = None,
        details: Mapping[str, object] | None = None,
    ) -> AuditEventRecord:
        with self._lock, self.connection:
            return self._append_audit_event_locked(
                actor_principal_id=actor_principal_id, session_id=session_id,
                matter_id=matter_id, request_id=request_id, action=action,
                outcome=outcome, object_type=object_type, object_id=object_id,
                details=details,
            )

    def _append_audit_event_locked(
        self,
        *,
        actor_principal_id: str | None,
        session_id: str | None,
        matter_id: str | None,
        request_id: str,
        action: str,
        outcome: str,
        object_type: str | None = None,
        object_id: str | None = None,
        details: Mapping[str, object] | None = None,
    ) -> AuditEventRecord:
        request = self._safe_text(request_id, label="Audit request", maximum=96)
        action_value = self._safe_text(action, label="Audit action", maximum=80)
        if not _AUDIT_NAME.fullmatch(action_value):
            raise ValueError("invalid audit action")
        if outcome not in {"success", "denied", "failure"}:
            raise ValueError("invalid audit outcome")
        kind = None
        identifier = None
        if object_type is not None:
            kind = self._safe_text(object_type, label="Audit object type", maximum=80)
            if not _AUDIT_NAME.fullmatch(kind):
                raise ValueError("invalid audit object type")
        if object_id is not None:
            identifier = self._safe_text(object_id, label="Audit object", maximum=100)
        encoded = self._audit_details(details)
        event_id = f"audit-{uuid.uuid4().hex}"
        occurred_at = self._now()
        self.connection.execute(
            "INSERT INTO workbench_audit_event("
            "event_id,occurred_at,actor_principal_id,session_id,matter_id,request_id,"
            "action,outcome,object_type,object_id,details_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                event_id,
                occurred_at,
                actor_principal_id,
                session_id,
                matter_id,
                request,
                action_value,
                outcome,
                kind,
                identifier,
                encoded,
            ),
        )
        row = self.connection.execute(
            "SELECT event_id,occurred_at,actor_principal_id,session_id,matter_id,"
            "request_id,action,outcome,object_type,object_id,details_json "
            "FROM workbench_audit_event WHERE event_id=?",
            (event_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError("audit event did not persist")
        return self._audit_event(row)

    def audit_events(self, matter_id: str | None = None) -> tuple[AuditEventRecord, ...]:
        query = (
            "SELECT event_id,occurred_at,actor_principal_id,session_id,matter_id,"
            "request_id,action,outcome,object_type,object_id,details_json "
            "FROM workbench_audit_event"
        )
        parameters: tuple[object, ...] = ()
        if matter_id is not None:
            query += " WHERE matter_id=?"
            parameters = (matter_id,)
        query += " ORDER BY occurred_at,event_id"
        with self._lock:
            rows = self._rows(query, parameters)
        return tuple(self._audit_event(row) for row in rows)

    def member_access_seen(self, matter_id: str, principal_id: str, *, since: str) -> bool:
        """Whether a current member opened this matter after the current grant."""
        with self._lock:
            row = self.connection.execute(
                "SELECT 1 FROM workbench_audit_event WHERE matter_id=? "
                "AND actor_principal_id=? AND occurred_at>? AND outcome='success' "
                "AND action IN ('matter.home','matter.open') LIMIT 1",
                (matter_id, principal_id, since),
            ).fetchone()
        return row is not None

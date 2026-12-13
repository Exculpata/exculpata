"""Identity, sessions, memberships and access audit records."""
from __future__ import annotations

from case_intelligence.legacy_names import LEGACY_STEM
import json
import re
import sqlite3
import uuid
from contextlib import nullcontext
from typing import Mapping

from . import _IDENTIFIER
from ..store_records import (
    AuditEventRecord,
    MatterMembershipRecord,
    PrincipalRecord,
    SessionRecord,
    WorkspaceProblem,
)

_PRINCIPAL_PROVIDER = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_PRINCIPAL_ID = re.compile(r"^[a-z][a-z0-9-]{7,99}$")
_AUDIT_NAME = re.compile(r"^[a-z][a-z0-9_.-]{2,80}$")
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
    "open",
    "partial",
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
}
AUTOMATIC_DISCOVERY_PRINCIPAL = "system-automatic-discovery"


class AccessStoreMixin:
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

    def _principal_row(self, principal_id) -> sqlite3.Row | None:
        return self._one(
            "SELECT principal_id,provider,provider_subject,display_name,login_name,"
            "active,created_at,last_seen_at FROM workbench_principal WHERE principal_id=?",
            (principal_id,),
        )

    def _principal_identity(self, provider: str, provider_subject: str, display_name: str):
        provider = self._safe_text(provider, label="Identity provider", maximum=64)
        if not _PRINCIPAL_PROVIDER.fullmatch(provider) or provider == "system":
            raise WorkspaceProblem("Identity provider is invalid.")
        subject = self._safe_text(provider_subject, label="Provider subject", maximum=512)
        name = self._safe_text(display_name, label="Display name", maximum=160)
        return provider, subject, name

    def upsert_principal(
        self,
        provider: str,
        provider_subject: str,
        display_name: str,
        login_name: str,
        *,
        preferred_principal_id: str | None = None,
    ) -> PrincipalRecord:
        provider_value, subject, name = self._principal_identity(provider, provider_subject, display_name)
        login = self._safe_text(login_name, label="Login name", maximum=255)
        now = self._now()
        with self._lock, self.connection:
            row = self._one(
                "SELECT principal_id,provider,provider_subject,display_name,login_name,"
                "active,created_at,last_seen_at FROM workbench_principal "
                "WHERE provider=? AND provider_subject=?",
                (provider_value, subject),
            )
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
            current = self._principal_row(principal_id)
        if current is None:
            raise RuntimeError("principal upsert did not persist")
        return PrincipalRecord(**current)

    def refresh_principal_display_name(
        self, provider: str, provider_subject: str, display_name: str, *,
        expected_display_name: str | None = None,
    ) -> None:
        """Refresh an existing identity without recording a sign-in or enabling it."""
        provider_value, subject, name = self._principal_identity(provider, provider_subject, display_name)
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
        row = self._principal_row(principal_id)
        if row is None:
            raise KeyError(principal_id)
        return PrincipalRecord(**row)

    def active_principals(self) -> tuple[PrincipalRecord, ...]:
        rows = self._rows(
            "SELECT principal_id,provider,provider_subject,display_name,login_name,"
            "active,created_at,last_seen_at FROM workbench_principal "
            "WHERE active=1 ORDER BY display_name,principal_id"
        )
        return tuple(PrincipalRecord(**row) for row in rows)

    def _session_row(self, session_id) -> sqlite3.Row | None:
        return self._one(
            "SELECT session_id,token_digest,principal_id,auth_method,application_roles,"
            "created_at,last_seen_at,idle_expires_at,absolute_expires_at,revoked_at "
            "FROM workbench_session WHERE session_id=?",
            (session_id,),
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
            row = self._session_row(session_id)
        if row is None:
            raise RuntimeError("session creation did not persist")
        return SessionRecord(**row)

    def resolve_session(
        self, token_digest: str, *, now: str, next_idle_expires_at: str, read_only: bool = False
    ) -> tuple[SessionRecord, PrincipalRecord] | None:
        if not re.fullmatch(r"[0-9a-f]{64}", token_digest):
            return None
        # Read-only authority checks may run inside a caller-owned transaction.
        # They must neither touch session state nor commit/roll back that unit.
        with self._lock, (nullcontext() if read_only else self.connection):
            row = self._one(
                "SELECT s.session_id,s.token_digest,s.principal_id,s.auth_method,s.application_roles,s.created_at,"
                "s.last_seen_at,s.idle_expires_at,s.absolute_expires_at,s.revoked_at,"
                "p.provider,p.provider_subject,p.display_name,p.login_name,p.active,"
                "p.created_at AS principal_created_at,p.last_seen_at AS principal_last_seen_at "
                "FROM workbench_session s JOIN workbench_principal p "
                "ON p.principal_id=s.principal_id WHERE s.token_digest=?",
                (token_digest,),
            )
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
            session_row = self._session_row(row["session_id"])
            principal_row = self._principal_row(row["principal_id"])
        if session_row is None or principal_row is None:
            return None
        return SessionRecord(**session_row), PrincipalRecord(**principal_row)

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
        row = self._session_row(session_id)
        if row is None:
            raise KeyError(session_id)
        return SessionRecord(**row)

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
            row = self._one(
                "SELECT next_path,expires_at,consumed_at "
                "FROM workbench_oidc_transaction WHERE state_digest=?",
                (state_digest,),
            )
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
            row = self._one(
                "SELECT next_path FROM workbench_oidc_transaction WHERE state_digest=?",
                (state_digest,),
            )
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
        rows = self._rows(
            "SELECT p.* FROM workbench_principal p JOIN workbench_team_group_member m "
            "ON m.principal_id=p.principal_id WHERE m.group_id=? ORDER BY p.display_name,p.principal_id",
            (group_id,),
        )
        return tuple(PrincipalRecord(**row) for row in rows)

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
            direct = self._one(
                "SELECT role FROM workbench_matter_membership WHERE matter_id=? "
                "AND principal_id=? AND state='active'", (matter_id, principal_id),
            )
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
        with self._immediate():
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
        with self._immediate():
            self._team_actor(actor_id, administrator_override)
            if self._one("SELECT 1 FROM workbench_team_group WHERE group_id=?", (group_id,)) is None:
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
        with self._immediate():
            if administrator_override:
                self._team_actor(actor_id, True)
            elif self.membership(matter_id, actor_id).role != "owner":
                raise WorkspaceProblem("Only a matter owner can change the case team.")
            if self._one("SELECT 1 FROM workbench_matter_lifecycle WHERE matter_id=? AND state='active'", (matter_id,)) is None:
                raise KeyError(matter_id)
            if self._one("SELECT 1 FROM workbench_team_group WHERE group_id=?", (group_id,)) is None:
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
        row = self._one(
            "SELECT mm.matter_id,mm.principal_id,mm.role,mm.state,mm.granted_by,"
            "mm.created_at,mm.updated_at,mm.revoked_at,p.display_name,p.login_name "
            "FROM workbench_effective_membership mm JOIN workbench_principal p "
            "ON p.principal_id=mm.principal_id "
            "JOIN workbench_matter_lifecycle ml ON ml.matter_id=mm.matter_id "
            "WHERE mm.matter_id=? AND mm.principal_id=? AND mm.state='active' "
            "AND p.active=1 AND ml.state='active'",
            (matter_id, principal_id),
        )
        if row is None:
            raise KeyError(matter_id)
        return MatterMembershipRecord(**row)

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
                row = self._one(
                    "SELECT 1 FROM workbench_matter matter "
                    "JOIN workbench_matter_lifecycle lifecycle "
                    "ON lifecycle.matter_id=matter.matter_id "
                    "JOIN workbench_principal principal "
                    "ON principal.principal_id=matter.owner_id "
                    "WHERE matter.matter_id=? AND matter.owner_id=? "
                    f"AND principal.active=1 AND {LEGACY_STEM}_principal_enabled(principal.provider,principal.provider_subject)=1 "
                    "AND lifecycle.state='purge_failed'",
                    (matter_id, actor),
                )
                if row is None:
                    raise
                return
        actor = self._safe_text(actor_id, label="Actor identity", maximum=100)
        principal = self.get_principal(actor)
        if not principal.active or not self.principal_enabled(principal.provider, principal.provider_subject):
            raise KeyError(matter_id)
        row = self._one(
            "SELECT 1 FROM workbench_matter matter "
            "JOIN workbench_matter_lifecycle lifecycle "
            "ON lifecycle.matter_id=matter.matter_id "
            "WHERE matter.matter_id=? AND lifecycle.state<>'deleted'",
            (matter_id,),
        )
        if row is None:
            raise KeyError(matter_id)

    def members(self, matter_id: str) -> tuple[MatterMembershipRecord, ...]:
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
        return tuple(MatterMembershipRecord(**row) for row in rows)

    def direct_members(self, matter_id: str) -> tuple[MatterMembershipRecord, ...]:
        """Retained direct grants, including disabled people, for grant management."""
        rows = self._rows(
            "SELECT mm.matter_id,mm.principal_id,mm.role,mm.state,mm.granted_by,"
            "mm.created_at,mm.updated_at,mm.revoked_at,p.display_name,p.login_name "
            "FROM workbench_matter_membership mm JOIN workbench_principal p "
            "ON p.principal_id=mm.principal_id WHERE mm.matter_id=? AND mm.state='active' "
            "ORDER BY p.display_name,p.principal_id", (matter_id,),
        )
        return tuple(MatterMembershipRecord(**row) for row in rows)

    def add_member(
        self,
        matter_id: str,
        target_principal_id: str,
        granted_by: str,
        *,
        administrator_override: bool = False,
    ) -> MatterMembershipRecord:
        with self._immediate():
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
            existing = self._one(
                "SELECT role FROM workbench_matter_membership "
                "WHERE matter_id=? AND principal_id=?",
                (matter_id, target_principal_id),
            )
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
        with self._immediate():
            if administrator_override:
                grantor_principal = self.get_principal(revoked_by)
                if not grantor_principal.active:
                    raise WorkspaceProblem("The administrator identity is not active.")
            else:
                grantor = self.membership(matter_id, revoked_by)
                if grantor.role != "owner":
                    raise WorkspaceProblem("Only a matter owner can change the case team.")
            target = self._one(
                "SELECT role FROM workbench_matter_membership WHERE matter_id=? AND principal_id=? AND state='active'",
                (matter_id, target_principal_id),
            )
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
        row = self._one(
            "SELECT event_id,occurred_at,actor_principal_id,session_id,matter_id,"
            "request_id,action,outcome,object_type,object_id,details_json "
            "FROM workbench_audit_event WHERE event_id=?",
            (event_id,),
        )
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
        rows = self._rows(query, parameters)
        return tuple(self._audit_event(row) for row in rows)

    def member_access_seen(self, matter_id: str, principal_id: str, *, since: str) -> bool:
        """Whether a current member opened this matter after the current grant."""
        row = self._one(
            "SELECT 1 FROM workbench_audit_event WHERE matter_id=? "
            "AND actor_principal_id=? AND occurred_at>? AND outcome='success' "
            "AND action IN ('matter.home','matter.open') LIMIT 1",
            (matter_id, principal_id, since),
        )
        return row is not None

    def _authorize_automatic_discovery(self, matter_id: str, actor_id: str, *, create: bool = True) -> None:
        """Allow only the inactive system principal, and only on an active matter.

        create=False (reads) never writes: before first use there is no principal
        row, hence no grant to refuse, and the read may proceed.
        """

        if actor_id != AUTOMATIC_DISCOVERY_PRINCIPAL:
            raise KeyError(matter_id)
        row = self._one(
            "SELECT 1 FROM workbench_matter_lifecycle WHERE matter_id=? AND state='active'",
            (matter_id,),
        )
        if row is None:
            raise KeyError(matter_id)
        # Never trust the identifier alone: a pre-existing row must be exactly the
        # inactive internal principal and must hold no matter access.
        lookup = "SELECT provider,provider_subject,active FROM workbench_principal WHERE principal_id=?"
        principal = self._one(lookup, (AUTOMATIC_DISCOVERY_PRINCIPAL,))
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
            principal = self._one(lookup, (AUTOMATIC_DISCOVERY_PRINCIPAL,))
        # Check raw grants: the effective-membership view hides inactive
        # principals, which is exactly what this one is.
        member = self._one(
            "SELECT 1 FROM workbench_matter_membership WHERE principal_id=? "
            "UNION ALL SELECT 1 FROM workbench_team_group_member WHERE principal_id=? LIMIT 1",
            (AUTOMATIC_DISCOVERY_PRINCIPAL, AUTOMATIC_DISCOVERY_PRINCIPAL),
        )
        if principal is None or tuple(principal) != ("system", "automatic-discovery", 0) or member:
            raise KeyError(matter_id)

from __future__ import annotations

from functools import cache
import hashlib
import inspect
import re
import sqlite3
import threading
from contextlib import closing
from importlib import resources
from pathlib import Path
from typing import Callable

from .matter_authority import check_transaction_connection


_WORKSPACE_SCHEMA_MOD = 100_000


def split_migration_sql(source: str, label: str) -> tuple[str, ...]:
    statements: list[str] = []
    statement = ""
    for line in source.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            stripped = statement.strip()
            if stripped and stripped.upper() != "PRAGMA FOREIGN_KEYS = ON;":
                statements.append(stripped)
            statement = ""
    if statement.strip():
        raise RuntimeError(f"Incomplete migration {label}.")
    return tuple(statements)


@cache
def _workspace_schema_epoch(catalog_fingerprint: str, extra_fingerprint: str) -> int:
    """Derive a deterministic 1..20,000 epoch from all migration SQL and guard code."""
    hasher = hashlib.sha256()
    hasher.update(catalog_fingerprint.encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(inspect.getsource(run_workspace_migrations).encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(extra_fingerprint.encode("utf-8"))
    return 1 + (int.from_bytes(hasher.digest()[:4], "big") % 20_000)


def workspace_schema_stamp(
    schema_version: int,
    *,
    catalog_fingerprint: str,
    extra_fingerprint: str,
) -> int:
    epoch = _workspace_schema_epoch(catalog_fingerprint, extra_fingerprint)
    return epoch * _WORKSPACE_SCHEMA_MOD + (schema_version % _WORKSPACE_SCHEMA_MOD)


def run_workspace_migrations(
    connection: sqlite3.Connection,
    *,
    catalog: tuple[
        tuple[tuple[str, tuple[str, ...]], ...],
        tuple[str, ...],
        tuple[tuple[str, tuple[str, ...]], ...],
        dict[str, tuple[str, ...]],
    ],
    catalog_fingerprint: str,
    extra_fingerprint: str,
    migrate_appearance: Callable[[sqlite3.Connection], None],
    migrate_source_roles: Callable[[sqlite3.Connection], None],
    migrate_case_lifecycle: Callable[[sqlite3.Connection], None],
    install_content_guards: Callable[[sqlite3.Connection], None],
) -> None:
    base, entity_discovery, later, conditional = catalog
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        # Re-check stamp after acquiring the write lock to avoid redundant
        # concurrent cold-start migrations.
        schema_version = int(connection.execute("PRAGMA schema_version").fetchone()[0])
        user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if schema_version > 0 and user_version == workspace_schema_stamp(
            schema_version,
            catalog_fingerprint=catalog_fingerprint,
            extra_fingerprint=extra_fingerprint,
        ):
            if connection.execute(
                "SELECT 1 FROM workbench_case_policy WHERE policy_version NOT IN (1,2) LIMIT 1"
            ).fetchone():
                raise RuntimeError("Unsupported case lifecycle policy version.")
            return

        case_policy_exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workbench_case_policy'"
        ).fetchone() is not None
        if case_policy_exists:
            migrate_case_lifecycle(connection)
        for name, statements in base:
            if case_policy_exists and name.endswith("0008_conversation_organization.sql"):
                continue
            for statement in statements:
                connection.execute(statement)
        report_section_columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(workbench_report_section)")
        }
        if "compilation_basis" not in report_section_columns:
            connection.execute(
                "ALTER TABLE workbench_report_section ADD COLUMN compilation_basis TEXT NOT NULL DEFAULT ''"
            )
        if "extractor_version" not in {
            row[1] for row in connection.execute("PRAGMA table_info(workbench_entity)")
        }:
            for statement in entity_discovery:
                connection.execute(statement)
        for name, statements in later:
            try:
                for statement in statements:
                    connection.execute(statement)
            except sqlite3.DatabaseError as exc:
                if connection.in_transaction:
                    connection.rollback()
                if (
                    name == "0047_discovery_identifier_case_uniqueness.sql"
                    and isinstance(exc, sqlite3.IntegrityError)
                    and connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workbench_discovery_identifier'"
                    ).fetchone()
                ):
                    rows = list(connection.execute(
                        "SELECT matter_id,identifier FROM workbench_discovery_identifier"
                    ))
                    counts: dict[tuple[str, str], int] = {}
                    for matter_id, value in rows:
                        key = (matter_id, value.casefold())
                        counts[key] = counts.get(key, 0) + 1
                    invalid = [
                        (matter_id, value)
                        for matter_id, value in rows
                        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,19}[0-9]{1,12}", value) is None
                        or counts[(matter_id, value.casefold())] > 1
                    ]
                    raise RuntimeError(
                        f"Team ID upgrade refused; resolve conflicting or unsupported values: {invalid!r}"
                    ) from exc
                raise
        needs_speech_grants = connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE name IN "
            "('workbench_matter_model_grant','workbench_model_destination') "
            "AND instr(sql, ?) = 0 LIMIT 1",
            ("'transcription'",),
        ).fetchone()
        pending_migrations: list[str] = []
        if needs_speech_grants:
            pending_migrations.append("migrations/sqlite/0052_speech_model_grants.sql")
        production_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(workbench_discovery_production)")
        }
        if "profile_positions_json" not in production_columns:
            pending_migrations.append("migrations/sqlite/0053_intake_dat_profile.sql")
        if not connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='workbench_review_sweep'"
        ).fetchone():
            pending_migrations.append("migrations/sqlite/0056_review_sweep.sql")
        for path in pending_migrations:
            for statement in conditional[path]:
                connection.execute(statement)
        if pending_migrations and case_policy_exists:
            install_content_guards(connection)
        media_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(workbench_media_job)")
        }
        if "dispatch_kind" not in media_columns:
            connection.execute(
                "ALTER TABLE workbench_media_job ADD COLUMN dispatch_kind TEXT DEFAULT 'private' "
                "CHECK(dispatch_kind IN ('private', 'api'))"
            )
        migrate_appearance(connection)
        migrate_source_roles(connection)
        migrate_case_lifecycle(connection)
        session_columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(workbench_session)")
        }
        if "application_roles" not in session_columns:
            connection.execute(
                "ALTER TABLE workbench_session ADD COLUMN application_roles "
                "TEXT NOT NULL DEFAULT '[]'"
            )
        research_columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(workbench_research_job)")
        }
        if "conversation_id" not in research_columns:
            connection.execute(
                "ALTER TABLE workbench_research_job ADD COLUMN conversation_id TEXT"
            )
        if "result_message_id" not in research_columns:
            connection.execute(
                "ALTER TABLE workbench_research_job ADD COLUMN result_message_id TEXT"
            )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS workbench_research_job_conversation_idx "
            "ON workbench_research_job(matter_id,conversation_id,created_at DESC,job_id)"
        )
        catalog_columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(workbench_source_catalog)")
        }
        decision_columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(workbench_review_decision)")
        }
        if "content_basis_digest" not in catalog_columns:
            connection.execute(
                "ALTER TABLE workbench_source_catalog ADD COLUMN "
                "content_basis_digest TEXT NOT NULL DEFAULT '' "
                "CHECK (content_basis_digest='' OR length(content_basis_digest)=64)"
            )
        if "source_basis_digest" not in decision_columns:
            connection.execute(
                "ALTER TABLE workbench_review_decision ADD COLUMN "
                "source_basis_digest TEXT NOT NULL DEFAULT '' "
                "CHECK (source_basis_digest='' OR length(source_basis_digest)=64)"
            )
        final_schema_version = int(connection.execute("PRAGMA schema_version").fetchone()[0])
        connection.execute(
            f"PRAGMA user_version = {workspace_schema_stamp(final_schema_version, catalog_fingerprint=catalog_fingerprint, extra_fingerprint=extra_fingerprint)}"
        )


def read_rows(connection: sqlite3.Connection, sql: str, parameters=()) -> list[sqlite3.Row]:
    """Drain and close one statement, including RETURNING, inside the caller's lock."""
    check_transaction_connection(connection)
    with closing(connection.execute(sql, parameters)) as cursor:
        return list(cursor)


class SQLiteStore:
    """Small explicit SQLite development adapter; one lock per connection."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.connection = sqlite3.connect(
            self.path, isolation_level=None, check_same_thread=False, timeout=5
        )
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=5000")
        self.connection.row_factory = sqlite3.Row
        self._migrate()

    def _migrate(self) -> None:
        exists = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migration'"
        ).fetchone()
        if exists:
            versions = [row[0] for row in self.connection.execute(
                "SELECT version FROM schema_migration ORDER BY version"
            )]
            if versions != [1]:
                raise RuntimeError("unsupported SQLite migration state")
            return
        sql = (
            resources.files("case_intelligence")
            .joinpath("migrations/sqlite/0001_slice1a.sql")
            .read_text(encoding="utf-8")
        )
        with self._lock:
            self.connection.executescript(
                "BEGIN IMMEDIATE;\n" + sql +
                "\nINSERT INTO schema_migration(version,applied_at) VALUES(1,strftime('%Y-%m-%dT%H:%M:%fZ','now'));\nCOMMIT;"
            )

    def register_matter(self, matter_id: str, display_name: str) -> None:
        if not matter_id.strip() or not display_name.strip():
            raise ValueError("matter identity is required")
        with self._lock, self.connection:
            self.connection.execute(
                "INSERT INTO matter_catalog(matter_id,display_name) VALUES(?,?) "
                "ON CONFLICT(matter_id) DO UPDATE SET display_name=excluded.display_name",
                (matter_id, display_name),
            )

    def transaction(self, *, immediate: bool = False):
        return _Transaction(self, immediate)

    def close(self) -> None:
        self.connection.close()


class _Transaction:
    def __init__(self, store: SQLiteStore, immediate: bool) -> None:
        self.store = store
        self.immediate = immediate

    def __enter__(self) -> sqlite3.Connection:
        self.store._lock.acquire()
        try:
            self.store.connection.execute("BEGIN IMMEDIATE" if self.immediate else "BEGIN")
        except BaseException:
            self.store._lock.release()
            raise
        return self.store.connection

    def __exit__(self, typ, _value, _traceback) -> None:
        try:
            self.store.connection.execute("COMMIT" if typ is None else "ROLLBACK")
        finally:
            self.store._lock.release()

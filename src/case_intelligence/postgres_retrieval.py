"""PostgreSQL retrieval migrations, version-bound upserts and scoped projection cleanup."""
from __future__ import annotations

import hashlib
import re
import uuid
from contextlib import nullcontext
from importlib import resources
from pathlib import Path
from typing import Callable, Sequence
from .retrieval_candidates import EmbeddingAdapter
from .hybrid_retrieval import DeterministicEmbeddingAdapter


_WORKBENCH_MATTER_ID = re.compile(r"^ci-matter-[0-9a-f]{32}$")


class PostgresMigrator:
    """Tiny idempotent migration seam; production connections persist the version table."""

    version = 1

    def __init__(
        self, migration_path: Path, *, applied_versions: set[int] | None = None,
        executor: Callable[[str], object] | None = None,
    ) -> None:
        self.migration_path = Path(migration_path)
        self.applied_versions = applied_versions if applied_versions is not None else set()
        self.executor = executor

    def migrate(self) -> bool:
        if self.version in self.applied_versions:
            return False
        sql = self.migration_path.read_text(encoding="utf-8")
        if self.executor is None:
            raise RuntimeError("migration executor is required")
        self.executor(sql)
        self.applied_versions.add(self.version)
        return True


def _packaged_postgres_migrations():
    directory = resources.files("case_intelligence").joinpath("migrations/postgresql")
    return tuple(sorted(
        (
            item for item in directory.iterdir()
            if item.name.endswith(".sql") and item.name[:4].isdigit()
        ),
        key=lambda item: item.name,
    ))


def postgres_migration_sql() -> str:
    """Load all ordered packaged migrations for parity inspection."""
    migrations = _packaged_postgres_migrations()
    return "\n".join(item.read_text(encoding="utf-8") for item in migrations)


def apply_postgres_migrations(cursor) -> tuple[int, ...]:
    """Apply only missing ordered migrations so later data is never re-narrowed."""
    cursor.execute("SELECT to_regclass(quote_ident(current_schema()) || '.review_schema_migration')")
    if cursor.fetchone()[0] is None:
        applied: set[int] = set()
    else:
        cursor.execute("SELECT version FROM review_schema_migration")
        applied = {int(row[0]) for row in cursor}
    for migration in _packaged_postgres_migrations():
        version = int(migration.name[:4])
        if version in applied:
            continue
        cursor.execute(migration.read_text(encoding="utf-8"))
        applied.add(version)
    return tuple(sorted(applied))


def _stage_unchanged_case_theory_citations(cursor, matter_id, document_id, units, source_version_id):
    """Keep complete ordered passage lists, allowing an audited source-version rebind."""
    digests = [hashlib.sha256(str(unit.text).encode("utf-8")).hexdigest() for unit in units]
    staging_page = f"citation-reindex-{uuid.uuid4().hex}"
    cursor.execute(
        """
        WITH replacements AS (
            SELECT 'chunk-' || position AS chunk_id, position - 1 AS ordinal, digest
            FROM unnest(%s::text[]) WITH ORDINALITY AS r(digest, position)
        ), old_chunks AS (
            SELECT chunk_id, ordinal, source_version_id,
                   encode(sha256(convert_to(text, 'UTF8')), 'hex') AS digest
            FROM review_chunk WHERE matter_id=%s AND document_id=%s
        ), changed AS (
            SELECT 1 FROM old_chunks c FULL JOIN replacements r ON c.ordinal = r.ordinal
            WHERE c.chunk_id IS NULL OR r.chunk_id IS NULL
               OR c.digest IS DISTINCT FROM r.digest
               OR (c.source_version_id = %s AND c.chunk_id IS DISTINCT FROM r.chunk_id)
        )
        INSERT INTO review_page(matter_id,document_id,page_id,page_number,text,source_version_id)
        SELECT %s,%s,%s,GREATEST(COALESCE(MAX(page_number),0),%s)+1,'',%s
        FROM review_page WHERE matter_id=%s AND document_id=%s
        HAVING NOT EXISTS (SELECT 1 FROM changed)
           AND (SELECT count(*) FROM old_chunks) = %s
           AND (SELECT count(DISTINCT source_version_id) FROM old_chunks) <= 1
        """,
        (digests, matter_id, document_id, source_version_id,
         matter_id, document_id, staging_page, max((int(unit.number) for unit in units), default=0),
         source_version_id, matter_id, document_id, len(units)),
    )
    cursor.execute(
        """
        WITH linked_chunks AS (
            SELECT c.* FROM review_chunk c
            WHERE c.matter_id=%s AND c.document_id=%s AND EXISTS (
                SELECT 1 FROM review_page p
                WHERE (p.matter_id,p.document_id,p.page_id) = (c.matter_id,c.document_id,%s)
            ) AND EXISTS (
                SELECT 1 FROM review_case_theory_link l
                WHERE (l.matter_id,l.document_id,l.chunk_id) =
                      (c.matter_id,c.document_id,c.chunk_id)
            )
        ), staged AS (
            INSERT INTO
                review_chunk(matter_id,document_id,page_id,chunk_id,ordinal,text,
                             source_version_id,excerpt_digest)
            SELECT matter_id,document_id,%s,%s || chunk_id,ordinal,text,
                   source_version_id,excerpt_digest
            FROM linked_chunks
            RETURNING chunk_id
        )
        UPDATE review_case_theory_link l SET chunk_id = staged.chunk_id
        FROM linked_chunks c JOIN staged ON staged.chunk_id = %s || c.chunk_id
        WHERE (l.matter_id,l.document_id,l.chunk_id) =
              (c.matter_id,c.document_id,c.chunk_id)
        """,
        (matter_id, document_id, staging_page, staging_page, staging_page, staging_page),
    )
    return staging_page


_DEFAULT_DEMO_EMBEDDER = DeterministicEmbeddingAdapter()


def upsert_postgres_document(
    connection, *, matter_id: str, matter_name: str, document_id: str,
    display_name: str, media_type: str, units: Sequence[object],
    embedder: EmbeddingAdapter | None = _DEFAULT_DEMO_EMBEDDER, source_version_id: str = "synthetic-v1",
    content_digest: str = "synthetic", byte_size: int = 0, storage_key: str = "pilot",
    ensure_schema: bool = True,
) -> None:
    """Replace the document projection. Pass embedder=None to store text with NULL vectors."""
    vectors = None
    if embedder is not None:
        vectors = embedder.embed([str(unit.text) for unit in units])
        if len(vectors) != len(units) or any(len(vector) != 768 for vector in vectors):
            raise RuntimeError("embedding adapter returned an invalid vector batch")
    transaction = connection.transaction() if connection.autocommit else nullcontext()
    with transaction, connection.cursor() as cursor:
        if ensure_schema:
            apply_postgres_migrations(cursor)
        cursor.execute(
            "INSERT INTO review_matter(matter_id,display_name) VALUES (%s,%s) "
            "ON CONFLICT (matter_id) DO UPDATE SET display_name=EXCLUDED.display_name",
            (matter_id, matter_name),
        )
        cursor.execute(
            "INSERT INTO review_document(matter_id,document_id,display_name,media_type,page_count,current_source_version_id) "
            "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (matter_id,document_id) DO UPDATE SET "
            "display_name=EXCLUDED.display_name,media_type=EXCLUDED.media_type,page_count=EXCLUDED.page_count,"
            "current_source_version_id=EXCLUDED.current_source_version_id",
            (matter_id, document_id, display_name, media_type, len(units), source_version_id),
        )
        cursor.execute(
            "INSERT INTO review_source_version(matter_id,document_id,source_version_id,content_digest,byte_size,media_type,storage_key,status) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,'ready') ON CONFLICT (matter_id,document_id,source_version_id) "
            "DO UPDATE SET status='ready'",
            (matter_id, document_id, source_version_id, content_digest, byte_size, media_type, storage_key),
        )
        staging_page = _stage_unchanged_case_theory_citations(
            cursor, matter_id, document_id, units, source_version_id,
        )
        cursor.execute(
            "DELETE FROM review_page WHERE matter_id=%s AND document_id=%s AND page_id<>%s",
            (matter_id, document_id, staging_page),
        )
        for ordinal, unit in enumerate(units):
            page_id = f"unit-{ordinal + 1}"
            chunk_id = f"chunk-{ordinal + 1}"
            cursor.execute(
                "INSERT INTO review_page(matter_id,document_id,page_id,page_number,text,source_version_id,line_start,line_end) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (matter_id, document_id, page_id, int(unit.number), str(unit.text), source_version_id,
                 getattr(unit, "line_start", None), getattr(unit, "line_end", None)),
            )
            vector = None
            if vectors is not None:
                vector = "[" + ",".join(f"{value:.8f}" for value in vectors[ordinal]) + "]"
            cursor.execute(
                "INSERT INTO review_chunk(matter_id,document_id,page_id,chunk_id,ordinal,text,embedding,line_start,line_end,source_version_id,excerpt_digest) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s::vector,%s,%s,%s,%s)",
                (matter_id, document_id, page_id, chunk_id, ordinal, str(unit.text), vector,
                 getattr(unit, "line_start", None), getattr(unit, "line_end", None), source_version_id,
                 getattr(unit, "excerpt_digest", hashlib.sha256(str(unit.text).encode("utf-8")).hexdigest())),
            )
        cursor.execute(
            """
            WITH restored AS (
                SELECT l.*, c.chunk_id AS new_chunk_id, c.source_version_id AS new_version,
                       encode(sha256(convert_to(c.text,'UTF8')), 'hex') AS new_digest
                FROM review_case_theory_link l
                JOIN review_chunk s USING(matter_id,document_id,chunk_id)
                JOIN review_chunk c ON (c.matter_id,c.document_id,c.ordinal) =
                                       (s.matter_id,s.document_id,s.ordinal) AND c.page_id<>s.page_id
                WHERE s.matter_id=%s AND s.document_id=%s AND s.page_id=%s
            ), audited AS (
                INSERT INTO review_case_theory_link_audit
                    (matter_id,claim_id,link_ordinal,assertion_id,document_id,chunk_id,
                     source_version_id,sha256,reason)
                SELECT matter_id,claim_id,ordinal,assertion_id,document_id,
                       substr(chunk_id,length(%s)+1),source_version_id,sha256,'version_rebound'
                FROM restored WHERE source_version_id<>new_version
            )
            UPDATE review_case_theory_link l
            SET chunk_id=r.new_chunk_id, source_version_id=r.new_version,
                sha256=CASE WHEN r.source_version_id<>r.new_version THEN r.new_digest ELSE r.sha256 END
            FROM restored r
            WHERE (l.matter_id,l.claim_id,l.ordinal)=(r.matter_id,r.claim_id,r.ordinal)
            """,
            (matter_id, document_id, staging_page, staging_page),
        )
        cursor.execute(
            "DELETE FROM review_page WHERE matter_id=%s AND document_id=%s AND page_id=%s",
            (matter_id, document_id, staging_page),
        )
        cursor.execute(
            "INSERT INTO review_processing_state(matter_id,document_id,stage,state,completed_units,total_units,source_version_id) "
            "VALUES (%s,%s,'native extraction','ready',%s,%s,%s) ON CONFLICT (matter_id,document_id,stage) "
            "DO UPDATE SET state='ready',completed_units=EXCLUDED.completed_units,total_units=EXCLUDED.total_units,"
            "source_version_id=EXCLUDED.source_version_id",
            (matter_id, document_id, len(units), len(units), source_version_id),
        )
    if not connection.autocommit:
        connection.commit()

def delete_postgres_document(connection, *, matter_id: str, document_id: str) -> None:
    """Delete one document and all derived rows under an explicit matter fence."""
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM review_document WHERE matter_id=%s AND document_id=%s",
                (matter_id, document_id),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def delete_postgres_matter_documents(connection, *, matter_id: str) -> None:
    """Clear one development matter before rebuilding its derived upload index."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM review_document WHERE matter_id=%s", (matter_id,))
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def delete_postgres_matter(connection, *, matter_id: str) -> None:
    """Delete one exact workbench matter and every derived PostgreSQL row."""

    if not isinstance(matter_id, str) or not _WORKBENCH_MATTER_ID.fullmatch(matter_id):
        raise ValueError("workbench matter identity is invalid")
    try:
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM review_matter WHERE matter_id=%s", (matter_id,))
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def retain_postgres_workbench_matters(
    connection,
    *,
    matter_ids: Sequence[str],
) -> None:
    """Remove derived rows for matters absent from the authoritative workspace."""
    retained = tuple(dict.fromkeys(matter_ids))
    if any(
        not isinstance(matter_id, str)
        or not _WORKBENCH_MATTER_ID.fullmatch(matter_id)
        for matter_id in retained
    ):
        raise ValueError("retained workbench matter identities are invalid")
    transaction = connection.transaction() if connection.autocommit else nullcontext()
    with transaction, connection.cursor() as cursor:
        if retained:
            cursor.execute(
                "DELETE FROM review_matter "
                "WHERE matter_id ~ '^ci-matter-[0-9a-f]{32}$' "
                "AND NOT (matter_id = ANY(%s))",
                (list(retained),),
            )
        else:
            cursor.execute(
                "DELETE FROM review_matter "
                "WHERE matter_id ~ '^ci-matter-[0-9a-f]{32}$'"
            )
    if not connection.autocommit:
        connection.commit()

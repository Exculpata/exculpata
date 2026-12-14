"""Transaction and cursor ownership for the rebuildable exact projection.

SQLite writes its FTS changes explicitly in the same transaction as the
positional list. A borrowed PostgreSQL connection is already migrated and
retains its caller's lifetime.
"""

from __future__ import annotations

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import threading
from uuid import uuid4

from .exact_candidates import condition, lookup
from .exact_postings import Posting, Source, field_rows

_APPLICATION_ID = int.from_bytes(b"EXQE")
_SQLITE_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS review_exact_meta (
    matter_id TEXT PRIMARY KEY, generation INTEGER NOT NULL DEFAULT 0,
    population INTEGER NOT NULL DEFAULT 0 CHECK(population>=0),
    eligible INTEGER NOT NULL DEFAULT 0 CHECK(eligible BETWEEN 0 AND population),
    cursor_key BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS review_exact_doc (
    id INTEGER PRIMARY KEY, matter_id TEXT NOT NULL REFERENCES review_exact_meta ON DELETE CASCADE,
    document_id TEXT NOT NULL, version TEXT NOT NULL, digest TEXT NOT NULL,
    address TEXT NOT NULL, state TEXT NOT NULL, body TEXT NOT NULL,
    positions BLOB NOT NULL, seal TEXT NOT NULL, UNIQUE(matter_id,document_id)
);
CREATE INDEX IF NOT EXISTS review_exact_gaps ON review_exact_doc(matter_id,document_id) WHERE state<>'ready';
CREATE VIRTUAL TABLE IF NOT EXISTS review_exact_grams USING fts5(
    body, content='review_exact_doc', content_rowid='id', tokenize='trigram case_sensitive 1'
);
CREATE TABLE IF NOT EXISTS review_exact_field (
    doc INTEGER NOT NULL REFERENCES review_exact_doc ON DELETE CASCADE, name TEXT NOT NULL,
    value_hash TEXT NOT NULL, prefix_hash TEXT NOT NULL, ordinal TEXT NOT NULL,
    PRIMARY KEY(doc,name,value_hash)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS review_exact_values ON review_exact_field(name,value_hash,doc);
CREATE INDEX IF NOT EXISTS review_exact_bounds ON review_exact_field(name,prefix_hash,ordinal,doc);
CREATE INDEX IF NOT EXISTS review_exact_intervals ON review_exact_field(doc) WHERE ordinal='interval';
PRAGMA application_id={_APPLICATION_ID};
PRAGMA user_version=1;
"""


def _sqlite(path) -> sqlite3.Connection:
    if str(path) != ":memory:":
        path = Path(path).absolute()
        if path.parent.resolve() != path.parent:
            raise ValueError("Unsafe exact-search directory")
        for suffix in ("", "-wal", "-shm", "-journal"):
            target = path.with_name(path.name + suffix)
            try:
                metadata = target.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1 or metadata.st_uid != os.geteuid():
                raise ValueError("Unsafe exact-search storage")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            metadata = os.fstat(fd)
            if metadata.st_nlink != 1 or not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
                raise ValueError("Private exact-search storage required")
        finally:
            os.close(fd)
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    try:
        db.execute("PRAGMA trusted_schema=OFF").close()
        db.execute("PRAGMA foreign_keys=ON").close()
        with closing(db.execute("PRAGMA user_version")) as cursor:
            version = cursor.fetchone()[0]
        if version not in (0, 1):
            raise ValueError("Unsupported projection version")
        if version:
            with closing(db.execute("PRAGMA application_id")) as cursor:
                if cursor.fetchone() != (_APPLICATION_ID,):
                    raise ValueError("Unrecognized projection file")
        if not version:
            with closing(db.execute("SELECT 1 FROM sqlite_master LIMIT 1")) as cursor:
                if cursor.fetchone():
                    raise ValueError("Unrecognized projection file")
            db.execute("PRAGMA journal_mode=WAL").close()
            db.executescript("BEGIN IMMEDIATE;\n" + _SQLITE_SCHEMA + "\nCOMMIT;").close()
        db.execute("PRAGMA synchronous=FULL").close()
        db.execute("PRAGMA temp_store=FILE").close()
        db.execute("PRAGMA cache_size=-16384").close()
        return db
    except BaseException:
        db.close()
        raise


class ProjectionDB:
    def __init__(self, path, connection=None, lock=None):
        if (path is None) == (connection is None):
            raise ValueError("Provide one exact-search storage backend")
        self.postgres = connection is not None
        self.db = connection if self.postgres else _sqlite(path)
        self.lock = lock or threading.RLock()
        self.closed = False

    def close(self):
        with self.lock:
            if not self.closed and not self.postgres:
                self.db.close()
            self.closed = True

    @contextmanager
    def transaction(self, *, write=False, single=False):
        with self.lock:
            if self.closed:
                raise RuntimeError("Exact-search storage is closed")
            if self.postgres:
                # An idle autocommit session runs a single stored operation
                # atomically. Nested callers still get their own savepoint.
                if single and self.db.autocommit and not self.db.info.transaction_status:
                    yield
                    return
                with self.db.transaction():
                    yield
                return
            self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN").close()
            try:
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def _statement(self, sql):
        return sql.replace("?", "%s") if self.postgres else sql

    @contextmanager
    def rows(self, sql, params=(), *, stream=False):
        options = {"name": "verified_" + uuid4().hex} if stream and self.postgres else {}
        with closing(self.db.cursor(**options)) as cursor:
            if options:
                cursor.itersize = 128
            cursor.execute(self._statement(sql), params)
            yield cursor

    def one(self, sql, params=()):
        with self.rows(sql, params) as rows:
            return rows.fetchone()

    def execute(self, sql, params=()):
        with self.rows(sql, params) as rows:
            return rows.rowcount

    def meta(self, matter):
        return self.one("SELECT generation,population,eligible,cursor_key FROM review_exact_meta "
                        "WHERE matter_id=?", (matter,)) or (0, 0, 0, b"")

    def lock_matter(self, matter):
        if self.postgres:
            self.one("SELECT review_exact_lock(?,?)", (matter, secrets.token_bytes(32)))
            return
        self.execute("INSERT INTO review_exact_meta(matter_id,cursor_key) VALUES (?,?) "
                     "ON CONFLICT(matter_id) DO NOTHING", (matter, secrets.token_bytes(32)))

    def _apply_postgres(self, matter, key, *, source=None, posting=None, force=False):
        payload = (None,) * 8 if source is None else (
            source.version, source.digest, source.address, posting.state, posting.body,
            posting.data, posting.seal, json.dumps(sorted(self.metadata_rows(source))),
        )
        changed, = self.one("SELECT review_exact_apply(?,?,?,?,?,?,?,?,?,?,?,?,?::jsonb)",
                            (matter, key, secrets.token_bytes(32), source is None, force, *payload))
        return changed

    def _advance(self, matter, population, eligible):
        self.execute("UPDATE review_exact_meta SET generation=generation+1, population=population+?, "
                     "eligible=eligible+? WHERE matter_id=?", (population, eligible, matter))

    def _previous(self, matter, key):
        return self.one("SELECT id,address,state,body FROM review_exact_doc WHERE matter_id=? AND document_id=?",
                        (matter, key))

    def _discard(self, old):
        self.execute("INSERT INTO review_exact_grams(review_exact_grams,rowid,body) VALUES ('delete',?,?)",
                     (old[0], old[3]))
        self.execute("DELETE FROM review_exact_doc WHERE id=?", (old[0],))

    @staticmethod
    def metadata_rows(source):
        return {(name, lookup(value), lookup(prefix), ordinal)
                for name, value, prefix, ordinal in field_rows(source.fields)}

    def fields_match(self, row_id, source):
        expected = self.metadata_rows(source)
        with self.rows("SELECT name,value_hash,prefix_hash,ordinal FROM review_exact_field WHERE doc=?",
                       (row_id,)) as rows:
            for row in rows:
                if row not in expected:
                    return False
                expected.remove(row)
        return not expected

    def remove(self, matter, key):
        if self.postgres:
            return self._apply_postgres(matter, key)
        old = self._previous(matter, key)
        if old is not None:
            self._discard(old)
            self._advance(matter, -1, -int(old[2] == "ready"))
        return old is not None

    def put(self, matter, source: Source, posting: Posting, *, force=False):
        if self.postgres:
            return self._apply_postgres(matter, source.key, source=source, posting=posting, force=force)
        old = self._previous(matter, source.key)
        if old:
            if not force and (source.address, posting.state) == old[1:3]:
                return False
            self._discard(old)
        params = (matter, source.key, source.version, source.digest, source.address, posting.state,
                  posting.body, posting.data, posting.seal)
        row_id, = self.one("INSERT INTO review_exact_doc(matter_id,document_id,version,digest,address,state,"
                           "body,positions,seal) VALUES(?,?,?,?,?,?,?,?,?) RETURNING id", params)
        self.execute("INSERT INTO review_exact_grams(rowid,body) VALUES(?,?)", (row_id, posting.body))
        values = [(row_id, *field) for field in sorted(self.metadata_rows(source))]
        if values:
            with closing(self.db.cursor()) as cursor:
                cursor.executemany(self._statement(
                    "INSERT INTO review_exact_field(doc,name,value_hash,prefix_hash,ordinal) VALUES(?,?,?,?,?)"
                ), values)
        self._advance(matter, int(old is None), int(posting.state == "ready") - int(bool(old and old[2] == "ready")))
        return True

    def highest_id(self):
        return self.one("SELECT COALESCE(MAX(id), 0) FROM review_exact_doc")[0]

    def appended(self, matter, highest, count, existing):
        """Replay only when every newly allocated row can be accounted for."""
        hint = "" if self.postgres else " NOT INDEXED"
        with self.rows("SELECT document_id FROM review_exact_doc" + hint +
                       " WHERE matter_id=? AND id>? ORDER BY id LIMIT ?", (matter, highest, count + 1)) as rows:
            added = [key for key, in rows]
        if len(added) != count:
            return None
        keys = [*existing, *added]
        marks = ",".join("?" for _ in keys)
        return self.rows("SELECT document_id,version,digest,address,state,body,positions,seal "
                         f"FROM review_exact_doc WHERE matter_id=? AND document_id IN ({marks}) "
                         "AND state='ready' ORDER BY document_id", (matter, *keys), stream=True)

    def _probe(self, condition, stop):
        with self.rows(condition.selector + " LIMIT ?", (*condition.args, stop)) as rows:
            return sum(1 for _ in rows)

    def candidates(self, matter, plan, attributes):
        clause = condition(plan.expression, postgres=self.postgres, sensitive=plan.case_sensitive,
                           attributes=attributes, probe=None if self.postgres else self._probe)
        # SQLite otherwise chooses the (matter_id,document_id) ordering
        # index and visits every row of the matter for a single rare word.
        hint = " NOT INDEXED" if not self.postgres and clause and clause.indexed else ""
        select = ("SELECT d.document_id,d.version,d.digest,d.address,d.state,d.body,d.positions,d.seal "
                  f"FROM review_exact_doc d{hint} WHERE d.matter_id=? AND d.state='ready'")
        params = [matter]
        if clause:
            select += " AND " + clause.sql
            params.extend(clause.args)
        return self.rows(select + " ORDER BY d.document_id", tuple(params), stream=True)

    def scope(self, matter, allowed):
        if allowed is None:
            with self.rows("SELECT document_id,state FROM review_exact_doc "
                           "WHERE matter_id=? AND state<>'ready' ORDER BY document_id", (matter,)) as rows:
                return dict(rows)
        with self.rows("SELECT document_id,state FROM review_exact_doc WHERE matter_id=? "
                       "ORDER BY document_id", (matter,), stream=True) as rows:
            return {key: state if key in allowed else "excluded" for key, state in rows
                    if key not in allowed or state != "ready"}

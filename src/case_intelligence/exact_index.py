"""Verified exact-search projection, shared by SQLite FTS5 and PostgreSQL GIN.

The caller owns the authority snapshot. This module owns neither grants nor
originals. A rebuild can replace every row without modifying any source.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import replace
import hashlib
import hmac
import sqlite3
from typing import Callable, Iterable, Mapping
import zlib

from .exact_postings import Posting, Source, encode, identifier
from .exact_search import parse_indexed_query
from .exact_storage import ProjectionDB


INDEX_FILENAME = "verified-exact.sqlite3"


class ProjectionChanged(ValueError):
    """No result may be released under this cursor or source generation."""


class ReadConflict(ProjectionChanged):
    """A committed delta overlapped an otherwise valid read snapshot."""


def _require(authorize):
    if authorize() is not True:
        raise PermissionError("Exact-search access is unavailable")


def _cursor(secret: bytes, context: bytes, key: str) -> str:
    address = key.encode()
    return address.hex() + "." + hmac.digest(secret, context + address, "sha256").hex()


def _start(secret: bytes, context: bytes, after) -> str:
    if after is None:
        return ""
    if type(after) is str and after.isascii() and len(after) <= 1089 and secret:
        try:
            key = identifier(bytes.fromhex(after.partition(".")[0]).decode())
            if hmac.compare_digest(after, _cursor(secret, context, key)):
                return key
        except ValueError:
            pass
    raise ProjectionChanged("Search scope, query or sources changed. Start a new search.")


class _CandidateWindow:
    """Remember only row IDs for a single optimistic read, never evidence or grants."""

    def __init__(self):
        self.keys = []
        self.snapshot = None
        self.highest = None

    def select(self, db, matter, plan, attributes, snapshot, *, require_append):
        if self.snapshot is None:
            self.snapshot = snapshot
            self.highest = db.highest_id()
            return db.candidates(matter, plan, attributes)

        generation, population, _, secret = self.snapshot
        changes = snapshot[0] - generation
        # Every write advances generation. Only an insertion also adds one
        # to population. Clear and rebuild use a different lifetime key.
        if (secret and snapshot[3] == secret and 0 < changes <= 256
                and changes == snapshot[1] - population and len(self.keys) <= 256):
            selection = db.appended(matter, self.highest, changes, self.keys)
            if selection is not None:
                return selection
        if require_append:
            raise ReadConflict("Retry needs a full search under the mutation guard")
        return db.candidates(matter, plan, attributes)


class ExactIndex:
    def __init__(self, path=None, *, connection=None, lock=None):
        self._db = ProjectionDB(path, connection=connection, lock=lock)

    def close(self):
        self._db.close()

    def generation(self, matter: str) -> int:
        with self._db.transaction():
            return self._db.meta(identifier(matter))[0]

    def stamp(self, matter: str) -> str:
        with self._db.transaction():
            generation, count, eligible, key = self._db.meta(identifier(matter))
            return hashlib.sha256(key + encode([generation, count, eligible])).hexdigest()

    @contextmanager
    def _write(self, matter, *, single=False):
        identifier(matter)
        with self._db.transaction(write=True, single=single):
            if not (single and self._db.postgres):
                self._db.lock_matter(matter)
            yield self._db

    def put(self, matter: str, row: Mapping, *, force=False) -> bool:
        source = Source.read(identifier(matter), row)
        posting = Posting.build(source)
        with self._write(matter, single=True) as db:
            return db.put(matter, source, posting, force=force)

    def put_many(self, matter: str, rows: Iterable[Mapping], *, removed=(), force=False) -> int:
        """Publish one atomic delta. The caller selects the transaction boundary."""
        changed = 0
        with self._write(matter) as db:
            for key in removed:
                changed += db.remove(matter, identifier(key))
            for row in rows:
                source = Source.read(matter, row)
                changed += db.put(matter, source, Posting.build(source), force=force)
        return changed

    def remove(self, matter: str, key: str):
        with self._write(matter, single=True) as db:
            db.remove(matter, identifier(key))

    def clear(self, matter: str):
        """Retire only this projection and its cursor key, never the authority."""
        with self._write(matter) as db:
            if not db.postgres:
                with db.rows("SELECT id,body FROM review_exact_doc WHERE matter_id=?", (matter,)) as rows:
                    for row in rows:
                        db.execute("INSERT INTO review_exact_grams(review_exact_grams,rowid,body) "
                                   "VALUES ('delete',?,?)", row)
            db.execute("DELETE FROM review_exact_meta WHERE matter_id=?", (matter,))

    def invalidate(self, matter: str, keys: Iterable[str]):
        """Replace obsolete postings with durable, non-searchable work markers."""
        return self.put_many(matter, ({"document_id": key, "state": "pending",
                                       "source_version_id": "pending", "original_sha256": ""} for key in keys))

    def resume(self, matter: str, *, resolve: Callable, batch_size: int = 128):
        """Reopen pending work under the caller's source mutation fence."""
        if not 1 <= batch_size <= 1000:
            raise ValueError("Invalid indexing batch size")
        last, changed = "", 0
        while True:
            with self._write(matter) as db:
                with db.rows("SELECT document_id FROM review_exact_doc WHERE matter_id=? "
                             "AND state='pending' AND document_id>? ORDER BY document_id LIMIT ?",
                             (matter, last, batch_size)) as rows:
                    batch = [key for key, in rows]
                if not batch:
                    return changed
                for key in batch:
                    row = resolve(key)
                    if row is None:
                        db.remove(matter, key)
                        changed += 1
                    else:
                        source = Source.read(matter, row)
                        if source.key != key:
                            raise ProjectionChanged("Resolved source changed during indexing")
                        changed += db.put(matter, source, Posting.build(source))
                last = batch[-1]

    def bindings(self, matter: str):
        """Read projection addresses for reconciliation against authoritative inventory."""
        with self._db.transaction():
            with self._db.rows("SELECT document_id,version,digest,address,state FROM review_exact_doc "
                               "WHERE matter_id=?", (identifier(matter),), stream=True) as rows:
                return {key: (version, digest, address, state) for key, version, digest, address, state in rows}

    def search_stable(self, matter, query, *, mutation_guard, **options):
        """Retry only a concurrent change. Recheck grants and cursors from scratch."""
        window = _CandidateWindow()
        try:
            return self._search(matter, query, window, **options)
        except ReadConflict:
            pass
        # Only independent committed reads can be retried optimistically.
        # A prior snapshot contributes IDs, never proof, bytes or permissions.
        # Acquire the same publication fence for the final lifetime + grant
        # checks. A second collision forces a fully guarded, bounded retry.
        if all(options.get(name) is None for name in ("_accumulate", "allowed", "attributes", "after")):
            try:
                return self._search(matter, query, window, publish=mutation_guard, **options)
            except ReadConflict:
                pass
        with mutation_guard():
            return self._search(matter, query, window, **options)

    def search(self, matter: str, query: str, *, resolve: Callable, authorize: Callable,
               case_sensitive=False, limit=100, after=None, allowed=None, include_spans=True,
               attributes=None, offset=0, _accumulate=None):
        return self._search(matter, query, None, resolve=resolve, authorize=authorize, case_sensitive=case_sensitive,
                            limit=limit, after=after, allowed=allowed, include_spans=include_spans,
                            attributes=attributes, offset=offset, _accumulate=_accumulate)

    def _search(self, matter, query, window, *, resolve, authorize, publish=None, case_sensitive=False, limit=100,
                after=None, allowed=None, include_spans=True, attributes=None, offset=0, _accumulate=None):
        plan = parse_indexed_query(query, case_sensitive=case_sensitive)
        identifier(matter)
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Use a page size from 1 to 1000")
        if type(offset) is not int or offset < 0 or (offset and after is not None):
            raise ValueError("Choose either a cursor or a nonnegative offset")
        _require(authorize)
        attributes = attributes or {}
        if set(attributes) - {"role", "collection", "bates"}:
            raise ValueError("Unsupported workspace search metadata")
        scope = None if allowed is None else frozenset(allowed)
        hits = []
        total = remaining = 0
        with self._db.transaction():
            snapshot = self._db.meta(matter)
            generation, population, _, secret = snapshot
            context = hashlib.sha256(encode([
                matter, plan.to_dict(), limit, generation, sorted(scope) if scope is not None else None, attributes,
            ])).digest()
            start = _start(secret, context, after)
            gaps = self._db.scope(matter, scope)
            capture = window is not None and window.snapshot is None
            selection = (window.select(self._db, matter, plan, attributes, snapshot,
                                       require_append=publish is not None) if window is not None
                         else self._db.candidates(matter, plan, attributes))
            with selection as candidates:
                for key, version, digest, address, *posting in candidates:
                    if capture and len(window.keys) <= 256:
                        window.keys.append(key)
                    if scope is not None and key not in scope:
                        continue
                    _require(authorize)
                    row = resolve(key)
                    _require(authorize)
                    if row is None:
                        gaps[key] = "missing"
                        continue
                    source = Source.read(matter, row)
                    if (source.key, source.version, source.digest, source.address) != (key, version, digest, address):
                        gaps[key] = "stale"
                        continue
                    if attributes:
                        workspace = {name: values.get(key, ()) for name, values in attributes.items()}
                        source = replace(source, fields={**source.fields, **workspace})
                    visible = key > start and total >= offset and len(hits) < limit
                    try:
                        match = Posting(*posting).verify(source, plan, include_spans=include_spans and visible)
                    except (ValueError, KeyError, TypeError, IndexError, zlib.error) as exc:
                        raise ProjectionChanged("Invalid positional list. Rebuild exact search.") from exc
                    if match is None:
                        continue
                    proof, spans = match
                    if _accumulate is not None:
                        _accumulate(key, proof, visible)
                    total += 1
                    if key > start and total > offset:
                        remaining += 1
                    if visible:
                        hits.append({"document_id": key, "source_version_id": version,
                                     "original_sha256": digest, "spans": spans})
        result = {
            "hits": hits, "total": total, "generation": generation, "population": population,
            "eligible": population - len(gaps),
            "next": _cursor(secret, context, hits[-1]["document_id"]) if remaining > limit else None,
            "gaps": [{"document_id": key, "reason": reason} for key, reason in sorted(gaps.items())],
        }
        # A clear and rebuild can recreate the same public generation count.
        # The per-projection cursor key also identifies the lifetime we read.
        with publish() if publish is not None else nullcontext():
            with self._db.transaction():
                if snapshot != self._db.meta(matter):
                    raise ReadConflict("Search changed during verification. Start a new search.")
            _require(authorize)
            return result

    def audit(self, matter: str, *, resolve=None) -> dict[str, int]:
        """Count broken joins, truncated/corrupt frames and inventory disagreements."""
        db = self._db
        with db.transaction(write=not db.postgres):
            _, population, eligible, _ = db.meta(identifier(matter))
            orphans, = db.one("SELECT count(*) FROM review_exact_field f LEFT JOIN review_exact_doc d "
                              "ON d.id=f.doc WHERE d.id IS NULL")
            documents = searchable = corrupt = units = 0
            with db.rows("SELECT id,document_id,version,digest,address,state,body,positions,seal FROM review_exact_doc "
                         "WHERE matter_id=?", (matter,), stream=True) as rows:
                for row_id, key, version, digest, address, *values in rows:
                    posting = Posting(*values)
                    documents += 1
                    searchable += posting.state == "ready"
                    try:
                        units += sum(1 for _ in posting.unpack(address))
                        if resolve is not None:
                            row = resolve(key)
                            if row is None:
                                orphans += 1
                                continue
                            source = Source.read(matter, row)
                            if ((key, version, digest, address) != (
                                    source.key, source.version, source.digest, source.address)
                                    or Posting.build(source) != posting or not db.fields_match(row_id, source)):
                                corrupt += 1
                    except (ValueError, TypeError, KeyError, zlib.error):
                        corrupt += 1
            if not db.postgres:
                try:
                    db.execute("INSERT INTO review_exact_grams(review_exact_grams,rank) "
                               "VALUES('integrity-check',1)")
                except sqlite3.DatabaseError:
                    corrupt += 1
            corrupt += int((population, eligible) != (documents, searchable))
            return {"documents": documents, "units": units, "searchable": searchable,
                    "orphans": orphans, "corrupt": corrupt}

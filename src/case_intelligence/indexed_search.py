"""Incremental workbench projection and release of verified document pages."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field, replace
import hashlib
from itertools import batched
import math
import sqlite3
import threading
import weakref

from .exact_index import INDEX_FILENAME, ExactIndex, ProjectionChanged
from .exact_postings import Source, encode
from .exact_search import parse_indexed_query
from .exact_search_results import (
    ExactSearchChanged, ExactSearchPage, ExactSearchUnavailable,
    SearchGap, document_result, passage_preview, search_documents,
)
from .exact_sources import read_source, source_fields
from .upload_contracts import UploadProblem


@dataclass
class _Changes:
    """Live subscription. A missed event or an unknown stamp requires reconciliation."""

    epoch: str
    revision: int
    stamp: str | None = None
    pending: set[str] = field(default_factory=set)
    open_index: object = None

    def observe(self, change, matter, reference):
        if (self.epoch, self.revision + 1) != (change.epoch, change.revision):
            self.stamp = None
        self.pending.update(item.document_id for item in change.upserted)
        self.pending.update(change.removed_document_ids)
        self.revision = change.revision
        store = reference()
        if self.stamp is None or store is None or store._read_only:
            return
        # The registry has already committed. A projection failure must
        # invalidate the warm state but must never undo an admitted source.
        previous, self.stamp = self.stamp, None
        keys = tuple(item.document_id for item in change.upserted)
        with closing(self.open_index()) as index:
            if previous != index.stamp(matter):
                return
            rows = (read_source(store.get(key))[0] for key in keys)
            index.put_many(matter, rows, removed=change.removed_document_ids)
            self.pending.difference_update(keys, change.removed_document_ids)
            self.stamp = index.stamp(matter)

    def sync(self, index, matter, store, allowed, authorize):
        def reconcile(batch):
            changed = []
            for key in batch:
                document = store.documents.get(key)
                if document is None:
                    index.remove(matter, key)
                elif allowed is None or key in allowed:
                    row, _ = read_source(document)
                    if prior is None or prior.get(key, (None, None, None))[2] != Source.read(matter, row).address:
                        changed.append(row)
                else:
                    continue
                self.pending.discard(key)
            if changed:
                index.put_many(matter, changed)

        prior = None
        if self.revision != store.revision or self.stamp != index.stamp(matter):
            prior = index.bindings(matter)
            self.pending = set(store.documents) | set(prior)
            self.revision = store.revision
        if not self.pending:
            self.stamp = index.stamp(matter)
            return
        self.stamp = None
        for batch in batched(tuple(self.pending), 64):
            if not authorize():
                raise PermissionError("Exact-search access is unavailable")
            reconcile(batch)
        self.stamp = index.stamp(matter)


def _unavailable(exc):
    raise ExactSearchUnavailable(
        "An original or its search projection is unavailable. No exact total can be confirmed."
    ) from exc


def _explanation(document, plan, proof, units):
    item = document_result(document, units, plan, proof)
    previews = tuple({
        **passage_preview(unit, item.explanation, media_type=item.media_type), "position": position,
    } for position, unit in zip(item.passage_positions, item.passages, strict=True))
    return replace(item, previews=previews)


class IndexedExactSearchBackend:
    """One projection per matter, independent of ranked retrieval availability."""

    def __init__(self):
        self._subscriptions = weakref.WeakKeyDictionary()
        self._lock = threading.Lock()

    def _changes(self, store, matter, ephemeral, open_index):
        events = store.source_changes
        if ephemeral:
            return _Changes(events.epoch, store.revision)
        with self._lock:
            state = self._subscriptions.get(store)
            if state is None or state.epoch != events.epoch:
                state = _Changes(events.epoch, store.revision)
                reference = weakref.ref(store)
                events.subscribe(lambda change: state.observe(change, matter, reference))
                self._subscriptions[store] = state
            state.open_index = open_index
            return state

    def page(self, store, query, *, scope, allowed, attributes, verify_original, authorize,
             page, page_size, expected_fingerprint, case_sensitive, connection=None, lock=None,
             ephemeral=False, window=None):
        plan = parse_indexed_query(query, case_sensitive=case_sensitive)
        if page < 1 or page_size not in {25, 50, 100}:
            raise ValueError("Choose a positive page and a page size of 25, 50, or 100.")
        if not authorize():
            raise PermissionError("Exact-search access is unavailable")
        matter = scope[0]
        store._ensure_active()
        # An uncommitted in-memory import has no registry binding. It cannot
        # populate persistent postings or supply an original digest.
        if len(store.documents) != len(store.source_changes.by_document):
            if store.source_changes.by_document or any(
                    doc.digest or doc.stored_name or doc.origin != "upload" for doc in store.documents.values()):
                raise ExactSearchUnavailable("Source inventory changed. No exact total is available.")

            def fields_for(doc, units):
                return {**source_fields(doc, units),
                        **{name: items.get(doc.document_id, ()) for name, items in attributes.items()}}

            documents = (doc for key, doc in store.documents.items() if allowed is None or key in allowed)
            return search_documents(
                documents, query, scope=scope, page=page, page_size=page_size,
                expected_fingerprint=expected_fingerprint, parsed=plan, fields_for=fields_for, window=window,
            )
        ephemeral = ephemeral or store._read_only
        if ephemeral:
            connection = None
        path = None if connection is not None else ":memory:" if ephemeral else store.root / INDEX_FILENAME
        def open_index():
            return ExactIndex(path, connection=connection, lock=lock)

        state = self._changes(store, matter, ephemeral, open_index)
        try:
            with closing(open_index()) as index:
                state.sync(index, matter, store, allowed, authorize)
                return self._release(index, store, scope, plan, page, page_size, expected_fingerprint,
                                     allowed, attributes, authorize, verify_original, state.stamp, ephemeral, window)
        except (ExactSearchUnavailable, PermissionError):
            raise
        except ProjectionChanged as exc:
            state.stamp = None
            raise ExactSearchChanged("The exact-search projection changed.") from exc
        except (sqlite3.Error, OSError, RuntimeError, ValueError, KeyError, TypeError, UploadProblem) as exc:
            state.stamp = None
            _unavailable(exc)
        except Exception as exc:
            # Optional PostgreSQL driver errors must not leak SQL or source text.
            if connection is None or not type(exc).__module__.startswith("psycopg"):
                raise
            state.stamp = None
            _unavailable(exc)

    @staticmethod
    def _release(index, store, scope, plan, page, page_size, expected_fingerprint,
                 allowed, attributes, authorize, verify_original, stamp, ephemeral, window):
        # Private read-only requests rebuild in memory with a new cursor key.
        # Bind numbered pages to identical authorized content across requests.
        inventory = index.bindings(scope[0]) if ephemeral else stamp
        fingerprint = hashlib.sha256(encode([
            scope, plan.to_dict(), inventory, sorted(allowed) if allowed is not None else None, attributes,
        ])).hexdigest()
        if expected_fingerprint and fingerprint != expected_fingerprint:
            raise ExactSearchChanged("Search scope or content changed.")
        current = None
        selected = []

        def resolve(key):
            nonlocal current
            document = store.get(key)
            verify_original(key)
            row, units = read_source(document)
            current = document, units
            return row

        def retain(key, proof, visible):
            document, units = current
            if document.document_id != key:
                raise ProjectionChanged("Source changed during selection")
            if window is not None:
                window.add(document, units, plan, proof)
            elif visible:
                selected.append(_explanation(document, plan, proof, units))

        def lookup(number):
            return index.search(scope[0], plan.original, case_sensitive=plan.case_sensitive, resolve=resolve,
                                authorize=authorize, allowed=allowed, attributes=attributes, include_spans=False,
                                limit=page_size, offset=(number - 1) * page_size, _accumulate=retain)

        result = lookup(page)
        pages = max(1, math.ceil(result["total"] / page_size))
        if page > pages:
            page = pages
            selected.clear()
            result = lookup(page)
        reasons = {gap["document_id"]: gap["reason"] for gap in result["gaps"]}
        if allowed is not None:
            reasons.update((key, "excluded") for key in store.documents.keys() - allowed)
        if any(reason in {"missing", "stale"} for reason in reasons.values()):
            raise ProjectionChanged("Search evidence changed during verification")
        gaps = tuple(SearchGap(key, store.get(key).display_name, reason) for key, reason in sorted(reasons.items()))
        labels = {"pending": "Not ready", "unreadable": "Not ready", "incomplete": "Incomplete page coverage",
                  "excluded": "Outside search scope"}
        exclusions = Counter(labels.get(gap.reason, "No searchable text") for gap in gaps)
        for hit, item in zip(result["hits"] if window is None else (), selected, strict=True):
            key = hit["document_id"]
            document = store.get(key)
            if (item.document_id, document.version_id, document.digest) != (
                    key, hit["source_version_id"], hit["original_sha256"]):
                raise ProjectionChanged("Search evidence changed before release")
        if index.stamp(scope[0]) != stamp:
            raise ProjectionChanged("Search changed before release")
        if not authorize():
            raise PermissionError("Exact-search access is unavailable")
        return ExactSearchPage(plan, tuple(selected), result["total"], result["eligible"], len(store.documents),
                               dict(exclusions), page, pages, page_size, fingerprint, gaps)

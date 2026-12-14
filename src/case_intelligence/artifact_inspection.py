"""One local inspection worker per workbench. No persistent copies of findings."""
from __future__ import annotations

from collections import OrderedDict
import json
import threading
from pathlib import Path

from .case_assistant_calculations import AssistantAccessError
from .discovery_forensics import inspect_document
from .recording_forensics import calibration_rows
from .upload_contracts import ARCHIVE_MEDIA_TYPES, DOCX_MEDIA_TYPE, MOBILE_MEDIA_TYPES, PPTX_MEDIA_TYPE


_MAX_PENDING = 10000
_MAX_CACHE_BYTES = 16 * 1024**2
_MAX_CACHE_ITEMS = 512
_MAX_WAIT = 30

_TABLES = {"text/csv", "text/tab-separated-values"}
_WORKBOOK = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def structured_candidate(doc, *, initial_only=False):
    """Schedule possible structured evidence. Validate the original at inspection."""
    if doc.media_type not in _TABLES | {_WORKBOOK, "application/pdf"}:
        return False
    try:
        for unit in doc.iter_parsed_units():
            text = unit.text.casefold().replace("_", " ").replace("-", " ")
            if (("balance" in text and any(key in text for key in (
                    "amount", "debit", "credit", "dr", "cr", "withdrawal", "deposit", "paid out", "paid in")))
                    or all(key in text for key in ("owner", "issuer", "shares", "outstanding"))
                    or (any(lat in text for lat in ("tower lat", "cell lat"))
                        and any(lon in text for lon in ("tower lon", "cell lon")))):
                return True
            if initial_only:
                break
        return False
    except (OSError, ValueError, RuntimeError):
        return False


def _table_candidate(doc):
    # This is a scheduling hint only. Re-read the actual header before admission.
    try:
        head = next(doc.iter_parsed_units(), None)
        return bool(head and head.text.startswith(
            "Row 1: 1: stream | 2: local_ms | 3: master_ms | 4: uncertainty_ms"
        ))
    except (OSError, ValueError, RuntimeError):
        return False


def is_calibration_document(store, doc):
    if (doc.media_type not in _TABLES or doc.origin != "upload"
            or doc.state != "ready" or not _table_candidate(doc)):
        return False
    try:
        with store.mutation_guard():
            if store.get(doc.document_id) is not doc:
                return False
            path = store.source_path(doc.document_id, verify_digest=True)
            raw = store._read_regular_file(path, 25 * 1024**2)
            return calibration_rows(Path(doc.display_name).suffix.lower(), raw) is not None
    except (OSError, KeyError, RuntimeError, ValueError):
        return False


def supports_inspection(doc):
    return (doc.origin == "upload" and doc.digest and doc.state != "changed"
            and (doc.media_type in _TABLES or doc.media_type in {_WORKBOOK, DOCX_MEDIA_TYPE, PPTX_MEDIA_TYPE}
                 or doc.media_type in MOBILE_MEDIA_TYPES.values()
                 or doc.media_type.startswith(("audio/", "video/"))
                 or doc.media_type in ARCHIVE_MEDIA_TYPES.values()
                 or doc.media_type in ("message/rfc822", "application/pdf", "image/jpeg", "image/tiff")))


def _key(matter_id, doc):
    return matter_id, doc.document_id, doc.version_id, doc.digest


def _gap(key, reason, status="withheld"):
    return dict(document_id=key[1], source_version_id=key[2], sha256=key[3], status=status,
                revision="local-inspection-v1", classification="review lead",
                findings=[], children=[], gaps=[reason])


class ArtifactInspection:
    """Schedule only identities. A worker cannot publish results or change the matter.

    Lock order is source guard followed by queue condition. The worker releases
    the condition before resolving or touching a source. Cache values are bytes,
    so a caller cannot accidentally change the next reviewer's report.
    """

    def __init__(self, *, resolve_matter, resolve_store, lifecycle):
        self._resolve_matter = resolve_matter
        self._resolve_store = resolve_store
        self._lifecycle = lifecycle
        self._cv = threading.Condition()
        self._pending = OrderedDict()
        self._cache = OrderedDict()
        self._size = 0
        self._worker = None
        self._busy = None
        self._discard = False
        self._stopping = False

    @property
    def running(self):
        with self._cv:
            return self._worker is not None and self._worker.is_alive()

    def has_cached(self, matter_id, document_id):
        with self._cv:
            return any(key[:2] == (matter_id, document_id) for key in self._cache)

    def _schedule(self, key, *, priority=False):
        with self._cv:
            if self._stopping or key in self._cache or key == self._busy:
                return
            if key not in self._pending and len(self._pending) >= _MAX_PENDING:
                return
            self._pending[key] = None
            if priority:
                self._pending.move_to_end(key, last=False)
            if self._worker is None:
                self._worker = threading.Thread(target=self._run, name="artifact-inspection", daemon=True)
                try:
                    self._worker.start()
                except RuntimeError:
                    self._worker = None
                    self._pending.clear()
            self._cv.notify_all()

    def changed(self, matter_id, change):
        if change.removed_document_ids:
            self._forget(matter_id, frozenset(change.removed_document_ids))
        for doc in change.upserted:
            if supports_inspection(doc) and (doc.media_type not in _TABLES | {_WORKBOOK}
                                   or doc.state == "ready" and (_table_candidate(doc)
                                                                or structured_candidate(doc, initial_only=True))):
                self._schedule(_key(matter_id, doc))
            elif doc.state == "changed":
                self._forget(matter_id, {doc.document_id})

    def _inspect(self, key):
        matter_id, doc_id, _, _ = key
        if self._lifecycle(matter_id).state != "active":
            return None
        store = self._resolve_store(self._resolve_matter(matter_id))
        with store.mutation_guard():
            doc = store.get(doc_id)
            if _key(matter_id, doc) != key or not supports_inspection(doc):
                return None
        report = inspect_document(store, doc)
        if self._lifecycle(matter_id).state != "active":
            return None
        if report["status"] == "withheld" and "original_changed" in report["gaps"]:
            return None
        return json.dumps(report, separators=(",", ":"), allow_nan=False).encode("ascii")

    def _run(self):
        with self._cv:
            while not self._stopping:
                if not self._pending:
                    self._cv.wait_for(lambda: self._pending or self._stopping, timeout=5)
                    if not self._pending:
                        break
                key, _ = self._pending.popitem(last=False)
                self._busy, self._discard = key, False
                self._cv.release()
                try:
                    result = self._inspect(key)
                except Exception:
                    # Worker errors cannot close intake or become a clean report.
                    result = None
                finally:
                    self._cv.acquire()
                if result and not self._discard and not self._stopping and len(result) <= _MAX_CACHE_BYTES:
                    self._cache[key] = result
                    self._size += len(result)
                    while self._size > _MAX_CACHE_BYTES or len(self._cache) > _MAX_CACHE_ITEMS:
                        self._size -= len(self._cache.popitem(last=False)[1])
                self._busy = result = None
                self._cv.notify_all()
            self._worker = None
            self._cv.notify_all()

    def _forget(self, matter_id, documents=None):
        def matches(key):
            return key[0] == matter_id and (documents is None or key[1] in documents)

        with self._cv:
            for key in list(self._pending):
                if matches(key):
                    del self._pending[key]
            for key in list(self._cache):
                if matches(key):
                    self._size -= len(self._cache.pop(key))
            if self._busy and matches(self._busy):
                self._discard = True
            self._cv.notify_all()

    def cancel_matter(self, matter_id):
        """Purge must not retire a store while the decoder retains any original."""
        self._forget(matter_id)
        with self._cv:
            return self._cv.wait_for(lambda: not self._busy or self._busy[0] != matter_id, timeout=_MAX_WAIT)

    def close(self):
        with self._cv:
            self._stopping = self._discard = True
            self._cache.clear()
            self._pending.clear()
            self._size = 0
            self._cv.notify_all()
            worker = self._worker
        if worker:
            worker.join()

    def _result(self, key, *, wait):
        with self._cv:
            if self._stopping:
                return _gap(key, "inspection_stopped")
            self._schedule(key, priority=True)
            if wait:
                self._cv.wait_for(lambda: self._stopping or (key not in self._pending and self._busy != key),
                                  timeout=_MAX_WAIT)
            if key == self._busy or key in self._pending:
                return _gap(key, "inspection_pending", status="pending")
            if key not in self._cache:
                return _gap(key, "inspection_unavailable")
            self._cache.move_to_end(key)
            return json.loads(self._cache[key])


def get_artifact_report(backend, matter_id, document, *, wait=True):
    """Authorize both sides of any wait. No cache hit exempts original verification."""
    bench = backend.bench
    key = _key(matter_id, document)

    def authorize():
        if not backend.authorize(matter_id, backend.actor_id):
            raise AssistantAccessError("Matter access denied.")

    authorize()
    try:
        matter = bench.workspace.get_matter_by_id(matter_id, backend.actor_id)
        store = bench.source_store(matter)
        with store.mutation_guard():
            if store.get(key[1]) is not document:
                raise AssistantAccessError("Document outside authorized inventory.")
        if not supports_inspection(document):
            report = _gap(key, "no_forensic_detector_for_this_source")
        else:
            can_wait = wait and not store._lock._is_owned() and not bench.workspace._lock._is_owned()
            report = bench.artifact_inspection._result(key, wait=can_wait)
        with store.mutation_guard():
            current = store.get(key[1])
            if current is not document or _key(matter_id, current) != key:
                return _gap(key, "original_changed")
            if report["status"] not in ("pending", "withheld"):
                store.source_path(key[1], verify_digest=True)
    except AssistantAccessError:
        raise
    except (KeyError, OSError, RuntimeError, ValueError):
        report = _gap(key, "original_changed")
    authorize()
    return report

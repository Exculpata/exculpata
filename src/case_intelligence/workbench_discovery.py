"""Entity and assertion services with bounded background discovery."""
from __future__ import annotations

from case_intelligence.legacy_names import LEGACY_STEM
from time import monotonic
import logging
import threading
import uuid
from dataclasses import dataclass
from typing import Callable
from .store.constraints import AUTOMATIC_DISCOVERY_PRINCIPAL


LOGGER = logging.getLogger(f"{LEGACY_STEM}.workbench")

MAX_AUTOMATIC_DISCOVERY_UNITS = 20000

# Bound one matter's steps per pass. Every step seals or processes durable work.
MAX_AUTOMATIC_DISCOVERY_STEPS = 400

@dataclass(frozen=True)
class AutomaticDiscoveryPass:
    units: int
    progress: int
    failed_matters: tuple[str, ...] = ()

class AutomaticDiscoveryCoordinator:
    """Find suggested people, things and dates after sources finish processing.

    Woken when a source becomes ready, and sweeps every active matter on start
    and at a slow interval so restarts and missed wake-ups converge. Work is
    bounded per pass; failures stay in the ledger and never reach a page.
    """

    def __init__(
        self,
        run_once: Callable[..., AutomaticDiscoveryPass],
        *,
        sweep_seconds: float = 900.0,
    ) -> None:
        self._run_once = run_once
        self._sweep = max(float(sweep_seconds), 30.0)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._sweep_due = True
        self._last_error = ""
        self._thread = threading.Thread(
            target=self._loop, name=f"{LEGACY_STEM}-discovery", daemon=True
        )
        self._thread.start()

    def wake(self, matter_id: str) -> None:
        with self._lock:
            self._pending.add(matter_id)
        self._wake.set()

    def _loop(self) -> None:
        last_sweep: float | None = None  # The first pass always sweeps.
        while not self._stop.is_set():
            self._wake.clear()
            with self._lock:
                matter_ids = tuple(sorted(self._pending))
                self._pending.clear()
            sweep = last_sweep is None or monotonic() - last_sweep >= self._sweep
            try:
                if sweep:
                    last_sweep = monotonic()
                    result = self._run_once(None, should_stop=self._stop.is_set)
                else:
                    result = (self._run_once(matter_ids, should_stop=self._stop.is_set)
                              if matter_ids else AutomaticDiscoveryPass(0, 0))
                handled = result.progress
                with self._lock:
                    self._last_error = (
                        "Automatic discovery needs administrator attention." if result.failed_matters else "")
                    if handled:
                        # More work may remain; continue without waiting.
                        if sweep:
                            last_sweep = None
                        self._pending.update(matter_ids)
                        self._wake.set()
            except Exception:
                with self._lock:
                    self._last_error = "Automatic discovery needs administrator attention."
            if self._stop.is_set():
                return
            self._wake.wait(self._sweep)

    def status(self) -> dict[str, object]:
        with self._lock:
            return {"enabled": True, "last_error": self._last_error}

    def close(self) -> None:
        # Wait for the worker to finish: a step checks the stop flag before every
        # source and unit, and callers close the source stores right after this.
        self._stop.set()
        self._wake.set()
        self._thread.join()


class AutomaticDiscovery:
    def entity_service(self, matter, *, automatic=False, store=None):
        from .entity_service import EntityService, current_reference_indexes, current_source_indexes
        # Capture the live store before the snapshot; callbacks keep validating
        # against that object without another shared-cache lookup.
        store = store if store is not None else self.source_store(matter)
        return EntityService(
            self.workspace.entity_repository(automatic=automatic),
            source_guard=store.mutation_guard,
            resolve_support=lambda token: self.notebook_reference_from_support(matter, token, store=store),
            load_note=self.workspace.notebook_item,
            load_references=self.workspace.notebook_references,
            validate_references=lambda references: current_reference_indexes(references,
                load_document=store.get,
                candidate_for=lambda document, unit, ordinal: self._candidate(matter, document, unit, ordinal),
                support_tokens=self._support_tokens,
                read_units=lambda document, ordinals: self.entity_unit_reader.iter_selected(
                    store, document, ordinals)),
            current_sources=lambda references: current_source_indexes(references, store.get),
        )

    def assertion_service(self, matter):
        from .assertion_service import AssertionService
        return AssertionService(self.workspace.assertion_repository(), self.entity_service(matter))

    def witness_inconsistency_service(self, matter):
        from .witness_inconsistency import WitnessInconsistencyService
        assertions = self.assertion_service(matter)
        return WitnessInconsistencyService(assertions.repository, assertions.entities)

    def entity_discovery(self, matter):
        from itertools import groupby
        from .entity_discovery import EntityDiscovery
        def load_units(coverages):
            for document_id, group in groupby(coverages, key=lambda row: row['document_id']):
                requested = {row['unit_ordinal']: row for row in group}
                try:
                    document = self.source_store(matter).get(document_id)
                    if document.state != 'ready':
                        raise KeyError(document_id)
                    for ordinal, unit in self.entity_unit_reader.iter_selected(self.source_store(matter), document, requested):
                        coverage = requested.get(ordinal)
                        if coverage is not None:
                            loaded = (unit.text, self._discovery_reference(matter, document, unit, ordinal))
                            requested.pop(ordinal)
                            yield coverage, loaded
                        if not requested:
                            break
                except (KeyError, OSError, ValueError, RuntimeError, TypeError):
                    pass
                for coverage in requested.values():
                    yield coverage, None
        return EntityDiscovery(self.entity_service(matter), load_units=load_units)

    def _discovery_reference(self, matter, document, unit, ordinal):
        candidate = self._candidate(matter, document, unit, ordinal)
        token = sorted(self._support_tokens(candidate))[0]
        return dict(document_id=candidate.document_id,
            source_version_id=candidate.source_version_id, source_name=candidate.source_name,
            location=candidate.citation, unit_number=unit.number, chunk_id=candidate.chunk_id,
            excerpt_digest=candidate.excerpt_digest, excerpt=candidate.text[:6000], support_token=token)

    def automatic_entity_discovery(self, matter, should_stop=None, *, store=None):
        """Discovery that runs as the inactive system principal after processing.

        should_stop() is also polled for every bounded read inside the source
        readers, so shutdown can interrupt a long scan or index build.
        """
        from .entity_discovery import DiscoveryStopped, EntityDiscovery
        def read_check(_chars):
            if should_stop():
                raise DiscoveryStopped()
        check = read_check if should_stop is not None else None
        def load_document(document_id, source_version_id, ordinals=None):
            store = self.source_store(matter)
            document = store.get(document_id)
            if document.state != 'ready' or document.version_id != source_version_id:
                raise KeyError(document_id)
            if ordinals is None:
                parsed = (document.iter_parsed_units(read_check=check) if check is not None
                          else document.iter_parsed_units())
                units = enumerate(parsed, 1)
            else:
                units = self.entity_unit_reader.iter_selected(store, document, ordinals, read_check=check)
            for ordinal, unit in units:
                if ordinal > MAX_AUTOMATIC_DISCOVERY_UNITS:
                    raise ValueError('Source exceeds the automatic discovery unit ceiling.')
                yield ordinal, unit.text, self._discovery_reference(matter, document, unit, ordinal)
        return EntityDiscovery(self.entity_service(matter, automatic=True, store=store), load_document=load_document)

    def automatic_discovery_progress(self, matter, *, store=None):
        """Coverage counts when automatic discovery is enabled; otherwise None."""
        if self.automatic_discovery is None:
            return None
        try:
            discovery = (self.automatic_entity_discovery(matter) if store is None
                         else self.automatic_entity_discovery(matter, store=store))
            return discovery.automatic_progress(matter.matter_id)
        except KeyError:
            return None

    def wake_automatic_discovery(self, matter):
        if self.automatic_discovery is not None:
            self.automatic_discovery.wake(matter.matter_id)

    def run_automatic_discovery_once(self, matter_ids=None, *, unit_limit=200):
        """Process newly ready sources for active matters; returns units handled."""
        return self.automatic_discovery_pass(matter_ids, unit_limit=unit_limit).units

    def automatic_discovery_pass(self, matter_ids=None, *, unit_limit=200,
                                 should_stop=None) -> "AutomaticDiscoveryPass":
        # unit_limit applies to each matter, so one large matter cannot starve the rest.
        """One bounded pass over active matters.

        Sealing a source (including an empty or unavailable one) counts as
        progress, so callers continue instead of waiting for the next sweep.
        A failure in one matter is recorded and the remaining matters still run.
        Every committed unit is audited in the same transaction as the unit.
        """
        units = progress = 0
        failed = []
        if matter_ids is None:
            matter_ids = self.workspace.active_matter_ids()
        stopping = should_stop or (lambda: False)
        for matter_id in matter_ids:
            if stopping():
                break
            try:
                matter = self.workspace.get_matter_by_id(matter_id)
            except KeyError:
                continue
            run_id = f"automatic-discovery-{uuid.uuid4().hex}"
            def audit_unit(event, matter=matter, run_id=run_id):
                # Called inside the unit's repository transaction (same
                # connection, re-entrant lock), so the record commits with it.
                self.workspace._append_audit_event_locked(
                    actor_principal_id=AUTOMATIC_DISCOVERY_PRINCIPAL, session_id=None,
                    matter_id=matter.matter_id, request_id=run_id, action="entity.discovery_unit",
                    outcome="success" if event["state"] == "processed" else "failure",
                    object_type="source", object_id=event["document_id"],
                    details={"count": event["count"], "unit_count": 1,
                             "state": {"processed": "completed", "failed": "failed",
                                       "invalidated": "attention"}[event["state"]]})
            matter_units = 0
            try:
                discovery = self.automatic_entity_discovery(matter, should_stop=stopping)
                discovery.prune_automatic(matter.matter_id)
                for _ in range(MAX_AUTOMATIC_DISCOVERY_STEPS):
                    if matter_units >= unit_limit or stopping():
                        break
                    try:
                        handled, sealed, retried = discovery.automatic_step(
                            matter.matter_id, unit_limit=min(25, unit_limit - matter_units),
                            audit_unit=audit_unit, should_stop=stopping)
                    except KeyError:
                        # Expected only when the matter just closed; anything else
                        # (such as a refused system principal) must be reported.
                        try:
                            self.workspace.get_matter_by_id(matter.matter_id)
                        except KeyError:
                            break
                        raise
                    if not handled and not sealed and not retried:
                        break
                    # Sealing and waiting-for-space attempts use the allowance too,
                    # so a matter that cannot admit anything does bounded work.
                    # Repeated attempts are not progress: the worker then waits
                    # for the next sweep or wake instead of retrying at once.
                    matter_units += handled + sealed + retried
                    units += handled
                    progress += handled + sealed
            except Exception:
                # Keep one matter's unreadable sources from stalling the others,
                # and leave a durable, content-free record for administrators.
                failed.append(matter_id)
                LOGGER.warning("Automatic discovery skipped a matter after an error.", exc_info=True)
                if matter_id not in self._automatic_discovery_reported:
                    try:
                        self.workspace.append_audit_event(
                            actor_principal_id=None, session_id=None, matter_id=matter_id,
                            request_id=run_id, action="entity.discovery_automatic", outcome="failure",
                            object_type="matter", object_id=matter_id, details={"state": "attention"})
                        self._automatic_discovery_reported.add(matter_id)
                    except Exception:
                        LOGGER.warning("Automatic discovery could not record a matter failure.", exc_info=True)
            else:
                self._automatic_discovery_reported.discard(matter_id)
        return AutomaticDiscoveryPass(units=units, progress=progress, failed_matters=tuple(failed))

"""Durable coverage and incremental findings for every extracted text range."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import logging
import sqlite3

from .generation_matter import generation_matter_scope
from .full_text_review_budget import DEFAULT_TEXT_POLICY as DEFAULT_TEXT_POLICY, TextReviewPolicy as TextReviewPolicy
from .text_review_repository import (
    text_ranges as text_ranges, FullTextReviewLedger, compact_locator, read_locator,
)


LOGGER = logging.getLogger(__name__)


def _release_text_export_lease(workspace, run_id):
    with workspace._lock:
        leases = workspace._text_review_export_leases
        remaining = leases[run_id] - 1
        if remaining:
            leases[run_id] = remaining
        else:
            del leases[run_id]


@contextmanager
def review_export_snapshot(workspace, matter_id, actor_id, run_id, *, administrator_override=False):
    """Keep a bundle's ledger and adjacent review artifacts on one read snapshot."""
    with workspace._lock:
        workspace.review_run(matter_id, actor_id, run_id, administrator_override=administrator_override)
        guarded = FullTextReviewLedger(workspace).enabled(run_id)
        if guarded:
            leases = workspace._text_review_export_leases
            leases[run_id] = leases.get(run_id, 0) + 1
    db = None
    try:
        db = sqlite3.connect(workspace.path.resolve().as_uri() + '?mode=ro', uri=True, check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        yield db
    finally:
        try:
            if db is not None:
                db.close()
        finally:
            if guarded:
                _release_text_export_lease(workspace, run_id)


class _LeasedTextExport:
    """Sequential iterator whose eager run lease also covers an unstarted body."""
    def __init__(self, workspace, run_id, iterator):
        self.workspace = workspace
        self.run_id = run_id
        self.iterator = iterator
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self.closed:
            raise StopIteration
        try:
            return next(self.iterator)
        except BaseException:
            self.close()
            raise

    def close(self):
        with self.workspace._lock:
            if self.closed:
                return
            self.closed = True
        try:
            self.iterator.close()
        finally:
            _release_text_export_lease(self.workspace, self.run_id)


def iter_text_export(workspace, matter_id, actor_id, run_id, format_name='json', *, administrator_override=False, _snapshot=None):
    """Admit a run-specific reader now; exhaust or close it on every exit.

    Admission and creator deletion share the workspace lock. This is deliberately
    an eager factory: a generator would leave a race before its first next().
    Bundle consumers use the same lease and must close on an abandoned export.
    """
    if format_name not in ('json', 'csv'):
        raise ValueError('Choose JSON or CSV for the full-text ledger.')
    # Creating the lazy iterator opens no database. Only after admission and
    # lease acquisition may the consumer start its independent read snapshot.
    stream = _LeasedTextExport(workspace, run_id, _iter_text_export(
        workspace, matter_id, actor_id, run_id, format_name, administrator_override=administrator_override, _snapshot=_snapshot))
    with workspace._lock:
        workspace.review_run(matter_id, actor_id, run_id, administrator_override=administrator_override)
        if not FullTextReviewLedger(workspace).enabled(run_id):
            raise KeyError(run_id)
        leases = workspace._text_review_export_leases
        leases[run_id] = leases.get(run_id, 0) + 1
        return stream


def _iter_text_export(workspace, matter_id, actor_id, run_id, format_name, *, administrator_override, _snapshot=None):
    """Stream one consistent snapshot, including failures and extraction records."""
    import csv
    import io
    workspace.review_run(matter_id, actor_id, run_id, administrator_override=administrator_override)
    # StreamingResponse awaits each next() serially, but successive calls (and
    # close()) may run on different workers. Standalone iterators own their
    # connection; bundle artifacts share their caller-owned read snapshot
    # sequentially. Neither connection is shared with workspace writes.
    db = _snapshot
    if db is None:
        db = sqlite3.connect(workspace.path.resolve().as_uri() + '?mode=ro', uri=True, check_same_thread=False)
        db.row_factory = sqlite3.Row
    try:
        if _snapshot is None:
            db.execute('BEGIN')
        run = db.execute("SELECT r.run_id,r.state,r.criterion_version_id,r.source_set_id,r.created_at,r.finished_at,"
            "v.instructions,v.include_guidance,v.exclude_guidance,t.policy_json FROM workbench_review_run r "
            "JOIN workbench_review_criterion_version v ON v.criterion_version_id=r.criterion_version_id "
            "JOIN workbench_text_review t ON t.run_id=r.run_id WHERE r.matter_id=? AND r.run_id=?", (matter_id, run_id)).fetchone()
        if run is None:
            raise KeyError(run_id)
        def records():
            method = dict(run)
            method['policy'] = json.loads(method.pop('policy_json'))
            notice = 'Full extracted-text coverage, with overlapping context. Canonical character ranges are not double-counted. Failed, empty, unavailable and invalidated work remains incomplete. Recognition of every relevant fact is not established.'
            from .pdf_coverage import PDF_SAVED_RESULT_NOTICE
            notice += ' ' + PDF_SAVED_RESULT_NOTICE
            yield {'record_type': 'method', **method, 'notice': notice}
            budget = db.execute('SELECT * FROM workbench_text_review_budget WHERE run_id=?',(run_id,)).fetchone()
            if budget is not None:
                yield {'record_type': 'budget', **dict(budget)}
            for table, order, kind in (
                ('workbench_text_review_source', 'document_id', 'source'),
                ('workbench_review_decision', 'ordinal,document_id', 'decision'),
                ('workbench_text_review_unit', 'document_id,unit_ordinal', 'unit'),
                ('workbench_text_review_chunk', 'document_id,unit_ordinal,chunk_ordinal', 'range'),
            ):
                cursor = db.execute(f'SELECT * FROM {table} WHERE run_id=? ORDER BY {order}', (run_id,))
                while batch := cursor.fetchmany(100):
                    workspace.review_run(matter_id, actor_id, run_id, administrator_override=administrator_override)
                    for row in batch:
                        record = {'record_type': kind, **dict(row)}
                        for key in ('policy_json', 'citation_json', 'citations_json'):
                            if key in record:
                                raw = record.pop(key)
                                try:
                                    record[key[:-5]] = json.loads(raw)
                                except (ValueError, TypeError):
                                    record[key] = raw
                                    record['locator_error'] = 'Stored locator is malformed; raw evidence retained for export.'
                        yield record
        if format_name == 'json':
            yield b'{"records":['
            for number, record in enumerate(records()):
                yield ((',' if number else '') + json.dumps(record, ensure_ascii=False, separators=(',', ':'))).encode('utf-8')
            yield b']}'
        elif format_name == 'csv':
            output = io.StringIO(newline='')
            writer = csv.writer(output)
            writer.writerow(('Record type', 'Source identifier', 'Unit ordinal', 'Range ordinal', 'State', 'Decision', 'Coverage start', 'Coverage end', 'Saved record JSON'))
            yield output.getvalue().encode('utf-8')
            for record in records():
                output.seek(0); output.truncate(0)
                # All free text is JSON-encoded so cells cannot begin as formulas.
                writer.writerow((record['record_type'], record.get('document_id',''), record.get('unit_ordinal',''),
                    record.get('chunk_ordinal',''), record.get('state',''), record.get('machine_decision', record.get('decision','')),
                    record.get('coverage_start',''), record.get('coverage_end',''), json.dumps(record, ensure_ascii=False)))
                yield output.getvalue().encode('utf-8')
        else:
            raise ValueError('Choose JSON or CSV for the full-text ledger.')
    finally:
        if _snapshot is None:
            db.close()


class _TextDigestMismatch(ValueError):
    pass


def _process_text_source(bench, run, decision, cancelled):
    """Process every frozen unit in order, resuming only unrecorded ranges."""
    from .evidence_contracts import EvidenceItem
    from .generation_errors import GenerationRejected
    from .workflow_jobs import ReviewDecisionResult, WorkflowFailure

    ledger = FullTextReviewLedger(bench.workspace)
    matter = bench._matter_by_id(run.matter_id)
    store = bench.source_store(matter)

    def source_identity(document):
        if document.units_file:
            path = store.derived / document.units_file
            if not store._units_file_is_safe(document.units_file):
                return None
            metadata = path.stat()
            return (document.version_id, document.state, document.units_file, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns)
        return (document.version_id, document.state, bench._document_content_basis(document))

    with store.mutation_guard():
        try:
            document = store.get(decision.document_id)
            valid = (document.state == 'ready' and document.version_id == decision.source_version_id
                     and decision.source_basis_digest and bench._document_content_basis(document) == decision.source_basis_digest)
            identity = source_identity(document)
        except (KeyError, OSError, RuntimeError):
            valid = False
            identity = None
        if not valid or identity is None:
            ledger.invalidate(run, decision.document_id)
            return ReviewDecisionResult('needs_attention', 'The frozen source is unavailable or changed; its replacement was not analyzed.', (), 'Start a new run for the current source.')

    def current_source():
        try:
            current = store.get(decision.document_id)
            return source_identity(current) == identity
        except (KeyError, OSError, RuntimeError):
            return False

    def safe_point():
        if cancelled():
            raise WorkflowFailure('Review cancelled.')
        bench.workspace.membership(run.matter_id, run.actor_id)

    def citation_for(unit, ordinal):
        candidate = bench._candidate(matter, document, unit, ordinal)
        payload = bench._workflow_citation_payload(bench._citation(matter, candidate, store))
        return compact_locator(payload, ordinal, unit.text)

    def inventory_units():
        for unit in document.iter_parsed_units():
            safe_point()
            if hashlib.sha256(unit.text.encode('utf-8')).hexdigest() != unit.excerpt_digest:
                raise _TextDigestMismatch('Extracted source text has a stale digest; repair extraction before review.')
            yield unit

    from .full_text_review_budget import policy_for
    with bench.workspace._lock:
        policy = policy_for(bench.workspace.connection, run.run_id)
    ledger.inventory(run, decision, inventory_units(), current_source=current_source, citation_for=citation_for)
    version = bench.workspace.review_criterion_version(run.matter_id, run.criterion_version_id)
    for ordinal, unit in enumerate(inventory_units(), 1):
        chunks = ledger.unit_chunks(run.run_id, decision.document_id, ordinal)
        if chunks and (chunks[0]['unit_digest'] != hashlib.sha256(unit.text.encode()).hexdigest() or not current_source()):
            ledger.invalidate(run, decision.document_id)
            break
        for chunk in chunks:
            if chunk['state'] != 'pending':
                continue
            safe_point()
            packet = unit.text[chunk['packet_start']:chunk['packet_end']]
            evidence = (EvidenceItem('S1', document.display_name, unit.location, packet,
                        'transcript' if document.media_type.startswith(('audio/', 'video/')) else 'document',
                        document_id=decision.document_id),)
            state, label = 'failed', ''
            rationale = 'This text range could not be classified; direct review is required.'
            ledger.charge_call(run)
            try:
                with generation_matter_scope(bench.workspace, run.matter_id):
                    classified = bench.generator.classify_source(criterion=version.instructions,
                        include_guidance=version.include_guidance, exclude_guidance=version.exclude_guidance, evidence=evidence,
                        output_tokens=policy.output_tokens)
                if classified.decision not in {'include', 'not_identified'} or (classified.decision == 'include' and classified.used_evidence_ids != ('S1',)):
                    raise GenerationRejected('Text classification did not retain exact source support')
                state, label, rationale = 'processed', ('include' if classified.decision == 'include' else 'exclude'), classified.rationale
            except Exception as exc:
                LOGGER.warning("Full-text review unit classification failed (%s)", type(exc).__name__)
            safe_point()
            with store.mutation_guard():
                if not ledger.record(run, decision, chunk, state=state, label=label, rationale=rationale, current_source=current_source):
                    break
    with store.mutation_guard():
        safe_point()
        if not current_source() or bench._document_content_basis(store.get(decision.document_id)) != decision.source_basis_digest:
            ledger.invalidate(run, decision.document_id)
        summary = ledger.source_summary(run.run_id, decision.document_id)
    states = summary['states']
    incomplete = summary['state'] != 'inventoried' or bool(summary['empty_units']) or not summary['unit_count'] or any(states.get(key) for key in ('failed', 'pending', 'invalidated'))
    label = 'included' if summary['included'] else 'needs_attention' if incomplete else 'excluded'
    rationale = (f"Reviewed {states.get('processed', 0):,} of {summary['chunk_count']:,} extracted text ranges "
        f"across {summary['unit_count']:,} units. {summary['included']:,} distinct supported findings; "
        f"{states.get('failed', 0):,} failed ranges; {states.get('pending', 0):,} pending; "
        f"{summary['empty_units']:,} empty units. See the full-text ledger for every recorded range.")
    return ReviewDecisionResult(label, rationale, summary['citations'],
        'Extraction or text-analysis gaps require direct review.' if incomplete else '')


def process_text_source(bench, run, decision, cancelled):
    from .full_text_review_budget import TextReviewLimit
    from .workflow_jobs import WorkflowFailure
    from .unit_stream import UnitRecordLimit
    try:
        return _process_text_source(bench, run, decision, cancelled)
    except _TextDigestMismatch as exc:
        from .workflow_jobs import ReviewDecisionResult
        FullTextReviewLedger(bench.workspace).invalidate(run, decision.document_id)
        return ReviewDecisionResult('needs_attention', str(exc), (), 'Repair extraction and start a new review.')
    except (TextReviewLimit, UnitRecordLimit) as exc:
        with bench.workspace._lock, bench.workspace.connection:
            bench.workspace.connection.execute("UPDATE workbench_text_review_budget SET limit_reason=? WHERE run_id=? AND EXISTS "
                "(SELECT 1 FROM workbench_review_run r WHERE r.run_id=workbench_text_review_budget.run_id AND r.state='running' AND r.attempts=? AND r.worker_id=?)",
                (str(exc), run.run_id, run.attempts, run.worker_id))
        raise WorkflowFailure(str(exc)) from exc


def _resolve_text_citations(bench, matter, values, *, hydrate, source_basis_digests=None, source_versions=None, export_bytes_remaining=None, scan_units=None):
    """Bound selected support while validating whole frozen sources in one pass."""
    from .workflow_jobs import WorkflowFailure
    if export_bytes_remaining is not None and (type(export_bytes_remaining) is not int or not 0 <= export_bytes_remaining <= 100 * 1024 * 1024):
        raise WorkflowFailure('Full-text portable export exceeds its citation budget.')
    grouped, order = {}, []
    for value in values:
        if len(order) >= 100:
            raise WorkflowFailure('A Report can resolve at most 100 full-text citations.')
        value = read_locator(json.dumps(value, ensure_ascii=False, separators=(',', ':')))
        if value.get('locator_kind') != 'text_unit' or type(value.get('unit_ordinal')) is not int:
            raise WorkflowFailure('Saved full-text locator does not identify a current extracted unit.')
        expected = grouped.setdefault(value['document_id'], {})
        if value['unit_ordinal'] in expected:
            raise WorkflowFailure('Saved full-text citations repeat an extracted unit.')
        expected[value['unit_ordinal']] = value
        order.append((value['document_id'], value['unit_ordinal']))
    if source_basis_digests is not None:
        if len(source_basis_digests) > 100 or any(document_id not in source_basis_digests for document_id in grouped):
            raise WorkflowFailure('The selected full-text source basis is missing or exceeds its bound.')
        for document_id in source_basis_digests:
            grouped.setdefault(document_id, {})
    resolved = {}
    store = bench.source_store(matter)
    with store.mutation_guard():
        for document_id, expected in grouped.items():
            document = store.get(document_id)
            if document.state != 'ready' or (source_versions is not None and document.version_id != source_versions.get(document_id)):
                raise WorkflowFailure('The frozen full-text source is unavailable or changed.')
            basis = hashlib.sha256()
            basis.update(('{"source_version":' + json.dumps(document.version_id) + ',"units":[').encode())
            units = document.iter_parsed_units() if scan_units is None else scan_units(document)
            for ordinal, unit in enumerate(units, 1):
                # Validate actual text even in uncited units, so stale per-unit
                # digest metadata cannot make a changed source look frozen.
                if hashlib.sha256(unit.text.encode()).hexdigest() != unit.excerpt_digest:
                    raise WorkflowFailure('The frozen full-text source contains changed text or stale digest metadata.')
                if ordinal > 1:
                    basis.update(b',')
                basis.update(json.dumps({'number': unit.number, 'digest': unit.excerpt_digest,
                    'line_start': unit.line_start, 'line_end': unit.line_end,
                    'start_ms': unit.start_ms, 'end_ms': unit.end_ms}, separators=(',', ':'), sort_keys=True).encode())
                if ordinal not in expected:
                    continue
                canonical = bench._workflow_citation_payload(bench._citation(matter, bench._candidate(matter, document, unit, ordinal)))
                current = compact_locator(canonical, ordinal, unit.text)
                saved = {key: val for key, val in expected.pop(ordinal).items() if key != 'bates_label'}
                if current != saved:
                    raise WorkflowFailure('The cited source unit changed before its outcome could be saved.')
                if hydrate:
                    if export_bytes_remaining is None:
                        if len(unit.text) > 6_000:
                            raise WorkflowFailure('This full-text unit exceeds the 6,000-character Report citation limit. Use the original ledger for its complete support.')
                    else:
                        export_bytes_remaining -= len(unit.text.encode('utf-8'))
                        if export_bytes_remaining < 0:
                            raise WorkflowFailure('Full-text portable export exceeds its citation budget; no partial export was created.')
                resolved[(document_id, ordinal)] = canonical if hydrate else current
            basis.update(b']}')
            if expected:
                raise WorkflowFailure('The cited source unit is no longer available.')
            if source_basis_digests is not None and basis.hexdigest() != source_basis_digests[document_id]:
                raise WorkflowFailure('The full-text source no longer matches its frozen content basis.')
    return tuple(resolved[key] for key in order)


def validate_text_citations(bench, matter, values, *, source_basis_digests=None, source_versions=None):
    """Stream each cited source once without materializing its unit population."""
    _resolve_text_citations(bench, matter, values, hydrate=False,
        source_basis_digests=source_basis_digests, source_versions=source_versions)


def resolve_text_report_citations(bench, matter, values, *, source_basis_digests=None, source_versions=None, scan_units=None):
    """Return <=100 canonical citations with complete, unsliced excerpts <=6,000.

    Optional frozen basis/version maps also validate listed sources with no
    citation. Each source is streamed once and every unit's actual digest is
    checked. An optional scan_units iterator can enforce one aggregate budget
    across multiple batches. Existing Report callers retain their own source
    budgets and snapshot/revision transaction.
    """
    return _resolve_text_citations(bench, matter, values, hydrate=True,
        source_basis_digests=source_basis_digests, source_versions=source_versions, scan_units=scan_units)


def resolve_text_export_citations(bench, matter, values, *, maximum_bytes, source_basis_digests, source_versions):
    """Hydrate complete source-check excerpts within the caller's remaining byte budget."""
    return _resolve_text_citations(bench, matter, values, hydrate=True,
        source_basis_digests=source_basis_digests, source_versions=source_versions,
        export_bytes_remaining=maximum_bytes)

"""Full-text review locators, inventory and coverage under the workspace lock."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
from typing import Iterable
from .full_text_review_budget import DEFAULT_TEXT_POLICY, TextReviewPolicy
from .store_records import WorkspaceProblem


def text_ranges(text: str, policy: TextReviewPolicy = DEFAULT_TEXT_POLICY):
    """Yield canonical coverage plus overlapping context; no suffix is omitted."""
    width = policy.packet_chars - 2 * policy.overlap_chars
    for start in range(0, len(text), width):
        end = min(len(text), start + width)
        packet_start, packet_end = max(0, start - policy.overlap_chars), min(len(text), end + policy.overlap_chars)
        yield start, end, packet_start, packet_end


class FullTextReviewLedger:
    def __init__(self, workspace):
        self.workspace = workspace

    def enabled(self, run_id):
        with self.workspace._lock:
            return self.workspace.connection.execute(
                "SELECT 1 FROM workbench_text_review WHERE run_id=?", (run_id,)
            ).fetchone() is not None

    def enable_locked(self, run_id, *, policy=None, scope_clause="", scope_parameters=()):
        """Called inside the source-run admission transaction."""
        from .full_text_review_budget import create_budget_locked
        policy = policy or DEFAULT_TEXT_POLICY
        db = self.workspace.connection
        run = db.execute("SELECT * FROM workbench_review_run WHERE run_id=?", (run_id,)).fetchone()
        db.execute("INSERT INTO workbench_text_review(run_id,policy_json) VALUES (?,?)",
                   (run_id, json.dumps(asdict(policy), sort_keys=True)))
        create_budget_locked(db, run_id, policy)
        db.execute(
            "INSERT INTO workbench_text_review_source(run_id,document_id,source_version_id,source_basis_digest,"
            "source_name,source_kind,source_state,extraction_note,reported_pages,state) "
            "SELECT ?,c.document_id,c.version_id,c.content_basis_digest,c.display_name,c.kind,c.source_state,"
            "c.state_label,c.page_count,CASE WHEN c.source_state='ready' THEN 'pending' ELSE 'unavailable' END "
            "FROM workbench_source_catalog c WHERE c.matter_id=?" + scope_clause,
            (run_id, run['matter_id'], *scope_parameters),
        )

    @contextmanager
    def writing(self, run, *, allow_cancel=False):
        store = self.workspace
        with store._lock, store.connection:
            store.connection.execute("BEGIN IMMEDIATE")
            current = store.connection.execute("SELECT * FROM workbench_review_run WHERE run_id=?", (run.run_id,)).fetchone()
            if (current is None or current['state'] != 'running' or current['attempts'] != run.attempts
                or current['worker_id'] != run.worker_id or (current['cancellation_requested'] and not allow_cancel)):
                raise WorkspaceProblem("This text review attempt is no longer active.")
            store.membership(run.matter_id, run.actor_id)
            try:
                yield store.connection
            except Exception as exc:
                from .full_text_review_budget import sql_limit
                limit = sql_limit(exc)
                if limit:
                    raise limit from exc
                raise

    def source_current_locked(self, db, run_id, document_id):
        return db.execute("SELECT 1 FROM workbench_text_review_source s JOIN workbench_review_run r ON r.run_id=s.run_id "
            "JOIN workbench_source_catalog c ON c.matter_id=r.matter_id AND c.document_id=s.document_id "
            "WHERE s.run_id=? AND s.document_id=? AND c.source_state='ready' AND c.version_id=s.source_version_id "
            "AND s.source_basis_digest!='' AND c.content_basis_digest=s.source_basis_digest", (run_id, document_id)).fetchone() is not None

    def inventory(self, run, decision, units: Iterable, *, current_source, citation_for=None):
        """Stage metadata in bounded transactions; only a sealed inventory is read."""
        with self.writing(run) as db:
            source = db.execute("SELECT state FROM workbench_text_review_source WHERE run_id=? AND document_id=?",
                                (run.run_id, decision.document_id)).fetchone()
            if source is None:
                raise WorkspaceProblem("The frozen text source is missing.")
            if source['state'] != 'pending':
                return
            if not self.source_current_locked(db, run.run_id, decision.document_id) or not current_source():
                self._invalidate_locked(db, run.run_id, decision.document_id)
                return
            # An interrupted inventory has no findings; rebuild its metadata.
            db.execute("DELETE FROM workbench_text_review_unit WHERE run_id=? AND document_id=?", (run.run_id, decision.document_id))
        from .full_text_review_budget import charge_inventory_locked, policy_for
        with self.workspace._lock:
            policy = policy_for(self.workspace.connection, run.run_id)
        unit_count = chars = chunks = empty = 0
        for ordinal, unit in enumerate(units, 1):
            digest = hashlib.sha256(unit.text.encode('utf-8')).hexdigest()
            width = policy.packet_chars - 2 * policy.overlap_chars
            chunk_count = (len(unit.text) + width - 1) // width
            # Resolve source references before acquiring the workspace write lock.
            citation = citation_for(unit, ordinal) if citation_for else {}
            with self.writing(run) as db:
                charge_inventory_locked(db, run.run_id, len(unit.text), chunk_count)
                db.execute("INSERT INTO workbench_text_review_unit(run_id,document_id,unit_ordinal,unit_number,"
                           "location,unit_digest,text_chars,chunk_count,state,citation_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (run.run_id, decision.document_id, ordinal, unit.number, unit.location, digest,
                            len(unit.text), chunk_count, 'pending' if chunk_count else 'empty',
                            json.dumps(citation, ensure_ascii=False, separators=(',', ':'))))
                cursor_start = db.execute("SELECT COALESCE(max(cursor),0)+1 FROM workbench_text_review_chunk WHERE run_id=?", (run.run_id,)).fetchone()[0]
                db.executemany("INSERT INTO workbench_text_review_chunk(run_id,document_id,unit_ordinal,chunk_ordinal,cursor,"
                               "coverage_start,coverage_end,packet_start,packet_end) VALUES (?,?,?,?,?,?,?,?,?)",
                               ((run.run_id, decision.document_id, ordinal, number, cursor_start + number - 1, *bounds)
                                for number, bounds in enumerate(text_ranges(unit.text, policy), 1)))
            unit_count += 1
            chars += len(unit.text)
            chunks += chunk_count
            empty += not chunk_count
        with self.writing(run) as db:
            if not self.source_current_locked(db, run.run_id, decision.document_id) or not current_source():
                self._invalidate_locked(db, run.run_id, decision.document_id)
                return
            db.execute("UPDATE workbench_text_review_source SET state='inventoried',inventory_sealed=1,unit_count=?,text_chars=?,chunk_count=?,empty_units=? "
                       "WHERE run_id=? AND document_id=?", (unit_count, chars, chunks, empty, run.run_id, decision.document_id))

    def _invalidate_locked(self, db, run_id, document_id):
        db.execute("UPDATE workbench_text_review_source SET state='invalidated' WHERE run_id=? AND document_id=?", (run_id, document_id))
        db.execute("UPDATE workbench_text_review_unit SET state='invalidated',citation_json='{}' WHERE run_id=? AND document_id=?", (run_id, document_id))
        db.execute("UPDATE workbench_text_review_chunk SET state='invalidated',decision='',rationale='',finding_key='' "
                   "WHERE run_id=? AND document_id=?", (run_id, document_id))

    def invalidate(self, run, document_id):
        with self.writing(run, allow_cancel=True) as db:
            self._invalidate_locked(db, run.run_id, document_id)

    def unit_chunks(self, run_id, document_id, ordinal):
        with self.workspace._lock:
            return tuple(dict(row) for row in self.workspace.connection.execute(
                "SELECT c.*,u.unit_digest,u.text_chars FROM workbench_text_review_chunk c JOIN workbench_text_review_unit u "
                "USING(run_id,document_id,unit_ordinal) WHERE c.run_id=? AND c.document_id=? AND c.unit_ordinal=? ORDER BY c.chunk_ordinal",
                (run_id, document_id, ordinal)))

    def record(self, run, decision, chunk, *, state, label='', rationale='', current_source):
        if state not in {'processed', 'failed'} or label not in {'', 'include', 'exclude'}:
            raise ValueError('Invalid text review outcome')
        if state == 'processed' and not label:
            raise ValueError('Processed text needs a verified outcome')
        with self.writing(run) as db:
            if not self.source_current_locked(db, run.run_id, decision.document_id) or not current_source():
                self._invalidate_locked(db, run.run_id, decision.document_id)
                return False
            key = hashlib.sha256((' '.join(rationale.casefold().split())).encode()).hexdigest() if label == 'include' else ''
            changed = db.execute("UPDATE workbench_text_review_chunk SET state=?,decision=?,rationale=?,finding_key=?,attempt=? "
                "WHERE run_id=? AND document_id=? AND unit_ordinal=? AND chunk_ordinal=? AND state='pending'",
                (state, label, rationale[:4_000], key, run.attempts, run.run_id, decision.document_id,
                 chunk['unit_ordinal'], chunk['chunk_ordinal'])).rowcount
            db.execute("UPDATE workbench_text_review_unit SET state=CASE "
                "WHEN EXISTS(SELECT 1 FROM workbench_text_review_chunk c WHERE c.run_id=workbench_text_review_unit.run_id "
                "AND c.document_id=workbench_text_review_unit.document_id AND c.unit_ordinal=workbench_text_review_unit.unit_ordinal AND c.state='pending') THEN 'pending' "
                "WHEN EXISTS(SELECT 1 FROM workbench_text_review_chunk c WHERE c.run_id=workbench_text_review_unit.run_id "
                "AND c.document_id=workbench_text_review_unit.document_id AND c.unit_ordinal=workbench_text_review_unit.unit_ordinal AND c.state='failed') THEN 'failed' ELSE 'processed' END "
                "WHERE run_id=? AND document_id=? AND unit_ordinal=?", (run.run_id, decision.document_id, chunk['unit_ordinal']))
            return bool(changed)

    def source_summary(self, run_id, document_id):
        with self.workspace._lock:
            db = self.workspace.connection
            source = dict(db.execute("SELECT * FROM workbench_text_review_source WHERE run_id=? AND document_id=?", (run_id, document_id)).fetchone())
            source['states'] = dict(db.execute("SELECT state,count(*) FROM workbench_text_review_chunk WHERE run_id=? AND document_id=? GROUP BY state", (run_id, document_id)))
            source['included'] = db.execute("SELECT count(DISTINCT unit_ordinal || ':' || finding_key) FROM workbench_text_review_chunk WHERE run_id=? AND document_id=? AND decision='include' AND state='processed'", (run_id, document_id)).fetchone()[0]
            source['citations'] = tuple(read_locator(row[0]) for row in db.execute(
                "SELECT u.citation_json FROM workbench_text_review_unit u WHERE u.run_id=? AND u.document_id=? AND EXISTS "
                "(SELECT 1 FROM workbench_text_review_chunk c WHERE c.run_id=u.run_id AND c.document_id=u.document_id AND c.unit_ordinal=u.unit_ordinal AND c.decision='include' AND c.state='processed') "
                "ORDER BY u.unit_ordinal LIMIT 12", (run_id, document_id)))
            return source

    def extraction_rows(self, matter_id, actor_id, run_id, *, after='', limit=100, administrator_override=False):
        self.workspace.review_run(matter_id, actor_id, run_id, administrator_override=administrator_override)
        with self.workspace._lock:
            return tuple(dict(row) for row in self.workspace.connection.execute(
                "SELECT * FROM workbench_text_review_source WHERE run_id=? AND document_id>? ORDER BY document_id LIMIT ?",
                (run_id, after, min(500, max(1, int(limit))))))

    def citation(self, matter_id, actor_id, run_id, document_id, unit_ordinal, *, administrator_override=False):
        self.workspace.review_run(matter_id, actor_id, run_id, administrator_override=administrator_override)
        with self.workspace._lock:
            row = self.workspace.connection.execute("SELECT citation_json FROM workbench_text_review_unit WHERE run_id=? AND document_id=? AND unit_ordinal=? AND state!='invalidated'",
                (run_id, document_id, unit_ordinal)).fetchone()
        if row is None:
            raise KeyError(unit_ordinal)
        return read_locator(row[0])

    def coverage(self, matter_id, actor_id, run_id, *, administrator_override=False):
        self.workspace.review_run(matter_id, actor_id, run_id, administrator_override=administrator_override)
        with self.workspace._lock:
            db = self.workspace.connection
            settings = db.execute("SELECT policy_json FROM workbench_text_review WHERE run_id=?", (run_id,)).fetchone()
            if settings is None:
                return None
            counters = tuple(db.execute("SELECT kind,state,count,characters FROM workbench_text_review_counter WHERE run_id=?", (run_id,)))
            budget = dict(db.execute("SELECT * FROM workbench_text_review_budget WHERE run_id=?", (run_id,)).fetchone())
        counts = {kind: {row['state']: row['count'] for row in counters if row['kind'] == kind and row['count']} for kind in ('source', 'unit', 'chunk', 'inventory')}
        unresolved = counts['inventory'].get('unresolved', 0)
        zero_units = counts['inventory'].get('zero_units', 0)
        characters = sum(row['characters'] for row in counters if row['kind'] == 'chunk')
        processed = sum(row['characters'] for row in counters if row['kind'] == 'chunk' and row['state'] == 'processed')
        has_gaps = bool(unresolved or zero_units or budget['legacy'] or budget['limit_reason'] or
            counts['source'].get('unavailable') or counts['source'].get('invalidated') or
            any(counts['unit'].get(state) for state in ('failed','pending','empty','invalidated')))
        notice = 'Every extracted text range has its own recorded outcome. Missing extraction and failed analysis remain separate. Completion does not establish that every relevant fact was recognized.'
        # Conditional wording covers frozen/removed sources without a population scan.
        from .pdf_coverage import PDF_SAVED_RESULT_NOTICE
        notice += ' ' + PDF_SAVED_RESULT_NOTICE
        return {'mode': 'full_text', 'policy': json.loads(settings[0]), 'sources': counts['source'], 'units': counts['unit'],
                'chunks': counts['chunk'], 'inventoried_characters': characters, 'processed_characters': processed,
                'inventory_complete': unresolved == 0, 'unresolved_inventory_sources': unresolved,
                'zero_unit_sources': zero_units, 'budget': budget, 'has_gaps': has_gaps,
                'notice': notice}

    def charge_call(self, run):
        from .full_text_review_budget import charge_call_locked
        with self.writing(run) as db:
            charge_call_locked(db, run.run_id)

    def delete(self, matter_id, actor_id, run_id):
        with self.workspace._lock, self.workspace.connection:
            self.workspace.connection.execute('BEGIN IMMEDIATE')
            run = self.workspace.review_run(matter_id, actor_id, run_id)
            if run.actor_id != self.workspace.membership(matter_id, actor_id).principal_id:
                raise WorkspaceProblem('Only the creator can delete this saved text review.')
            if run.state in ('queued', 'running'):
                raise WorkspaceProblem('Cancel the review and wait for its worker to stop before deleting it.')
            if not self.enabled(run_id):
                raise KeyError(run_id)
            if self.workspace._text_review_export_leases.get(run_id, 0):
                raise WorkspaceProblem('Wait for the active text-review download to finish before deleting this saved review.')
            self.workspace.connection.execute('DELETE FROM workbench_review_run WHERE run_id=?', (run_id,))
            return run

    def rows(self, matter_id, actor_id, run_id, *, after=0, limit=100, administrator_override=False):
        """Keyset-page sealed source inventories within frozen resource limits.

        Final synthesis consumers bind the terminal run/revision; active-run
        callers must refresh pending rows because outcomes can still change.
        """
        self.workspace.review_run(matter_id, actor_id, run_id, administrator_override=administrator_override)
        with self.workspace._lock:
            return tuple(dict(row) for row in self.workspace.connection.execute(
                "SELECT c.*,u.unit_number,u.location,u.unit_digest,u.citation_json,s.source_name,s.source_version_id,s.source_basis_digest "
                "FROM workbench_text_review_chunk c JOIN workbench_text_review_unit u USING(run_id,document_id,unit_ordinal) "
                "JOIN workbench_text_review_source s USING(run_id,document_id) WHERE c.run_id=? AND s.inventory_sealed=1 AND c.cursor>? ORDER BY c.cursor LIMIT ?",
                (run_id, max(0, int(after)), min(500, max(1, int(limit))))))


def compact_locator(payload, ordinal, text):
    from .full_text_review_budget import MAX_LOCATOR_BYTES, TextReviewLimit
    payload = {key: value for key, value in payload.items() if key not in {'excerpt', 'bates_label'}}
    payload.update(locator_kind='text_unit', unit_ordinal=ordinal, unit_digest=hashlib.sha256(text.encode()).hexdigest())
    if len(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()) > MAX_LOCATOR_BYTES:
        raise TextReviewLimit('A full-text unit locator exceeds its storage limit. Its identity was not truncated; this source requires direct review.')
    return payload


def read_locator(raw):
    from .full_text_review_budget import MAX_LOCATOR_BYTES
    if len(raw.encode()) > MAX_LOCATOR_BYTES:
        raise WorkspaceProblem('Saved full-text locator exceeds the supported bound; use its export for direct review.')
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise WorkspaceProblem('Saved full-text locator is malformed; its original value remains in the export.') from exc
    if not isinstance(value, dict) or (value.get('href') and not str(value['href']).startswith('/matters/')):
        raise WorkspaceProblem('Saved full-text locator cannot be opened safely; use its export for direct review.')
    return value

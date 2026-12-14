"""Bounded review and synthesis over frozen original source sets."""
from __future__ import annotations

from .generation_matter import generation_matter_scope
from .review_decision_service import changed_source, review_passages, source_is_current
from time import monotonic
import re
from typing import Callable
from .answer_queries import MAX_SEARCH_CHARS
from .text_review_repository import FullTextReviewLedger
from .generation import EvidenceItem
from .store_records import MatterRecord, ReviewDecisionRecord, ReviewRunRecord, WorkspaceProblem
from .workflow_jobs import ReviewDecisionResult, WorkflowFailure


# One validation pass spans every frozen ready source, including unsealed inventories.
MAX_SYNTHESIS_SCAN_CHARS = 10_000_000

MAX_SYNTHESIS_SCAN_UNITS = 20_000

MAX_SYNTHESIS_SCAN_SERIALIZED_CHARS = 128_000_000

MAX_SYNTHESIS_SCAN_RECORD_CHARS = 120_065_536

MAX_SYNTHESIS_SCAN_SECONDS = 5.0

_SYNTHESIS_SCAN_LIMIT = (
    "The frozen review exceeds the synthesis source-validation limit. "
    "No synthesis result was admitted or released. Use the saved review and originals."
)

class _FullTextSynthesisSourceScan:
    """Cooperative bounded reads, without materializing a source population."""

    def __init__(self):
        self.units = self.characters = self.serialized_characters = 0
        self.deadline = monotonic() + MAX_SYNTHESIS_SCAN_SECONDS

    def check(self):
        if (self.units > MAX_SYNTHESIS_SCAN_UNITS
                or self.characters > MAX_SYNTHESIS_SCAN_CHARS
                or self.serialized_characters > MAX_SYNTHESIS_SCAN_SERIALIZED_CHARS
                or monotonic() >= self.deadline):
            raise WorkspaceProblem(_SYNTHESIS_SCAN_LIMIT)

    def charge_read(self, characters):
        # The text reader charges <=65,536 Unicode characters per read, then
        # refuses over-budget input before retaining/decoding another record.
        # Serialized UTF-8 bytes are at most four times the character count.
        self.serialized_characters += characters
        self.check()

    def iter_units(self, document):
        from .unit_stream import UnitRecordLimit
        self.check()
        try:
            for unit in document.iter_parsed_units(budget_check=self.check,
                    read_check=self.charge_read, max_record_chars=MAX_SYNTHESIS_SCAN_RECORD_CHARS):
                self.units += 1
                self.characters += len(unit.text)
                # Refuse an oversized unit before making a UTF-8/hash copy.
                self.check()
                yield unit
            self.check()
        except WorkspaceProblem:
            raise
        except UnitRecordLimit as exc:
            raise WorkspaceProblem(_SYNTHESIS_SCAN_LIMIT) from exc
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise WorkspaceProblem("A frozen synthesis source has no valid bounded text reader.") from exc


class SourceReview:
    def _full_text_synthesis_service(self, matter: MatterRecord):
        """Compose narrow snapshot, source-verifier and shared-generation services."""
        from .full_text_synthesis import FullTextSynthesisService
        from .full_text_synthesis_repository import FullTextSynthesisRepository
        from .full_text_review import resolve_text_report_citations
        return FullTextSynthesisService(
            repository=FullTextSynthesisRepository(connection=self.workspace.connection,
                lock=self.workspace._lock, authorize=self.workspace.membership),
            resolve_originals=lambda locators, **basis: resolve_text_report_citations(
                self, matter, locators, scan_units=_FullTextSynthesisSourceScan().iter_units,
                **basis), generator=self.generator)

    def _validate_full_text_synthesis_sources(self, matter, prepared):
        """Caller holds the source guard and authorizes the actual reader/writer.

        Stream every ready frozen source, including uncited and omitted units.
        The repository owns metadata checks; the existing verifier owns bytes.
        Completed outputs keep their historical human-decision context.
        """
        from .synthesis_input import validate_prepared
        from .text_review_repository import compact_locator
        from .full_text_review import resolve_text_report_citations
        receipt = validate_prepared(prepared)
        if receipt["matter_id"] != matter.matter_id:
            raise WorkspaceProblem("The synthesis input belongs to another matter.")
        repository = self._full_text_synthesis_service(matter).repository
        with self.workspace._lock:
            repository.validate_source_scope_locked(receipt)
        scan = _FullTextSynthesisSourceScan()
        originals = {}
        for value in prepared["evidence"]:
            ordinal = re.fullmatch(r"chunk-([1-9][0-9]*)", value["chunk_id"])
            if ordinal is None:
                raise WorkspaceProblem("A saved synthesis original has no valid unit ordinal.")
            originals.setdefault(value["document_id"], []).append(
                compact_locator(value, int(ordinal[1]), value["excerpt"]))
        ready = [source for source in receipt["sources"] if source["source_state"] == "ready"]
        for start in range(0, len(ready), 100):
            batch = ready[start:start + 100]
            # Resolve saved citations while scanning each source once. Sharing
            # scan across batches also bounds uncited, omitted and unsealed units.
            locators = [locator for source in batch for locator in originals.pop(source["document_id"], ())]
            resolve_text_report_citations(self, matter, locators, scan_units=scan.iter_units,
                source_basis_digests={source["document_id"]: source["source_basis_digest"] for source in batch},
                source_versions={source["document_id"]: source["source_version_id"] for source in batch})
        if originals:
            raise WorkspaceProblem("A saved synthesis original is missing or changed.")
        # Source-set edits use the workspace lock, not the source-file guard.
        # Revalidate after the potentially lengthy actual-original scan so an
        # overlapping set edit cannot release a result for the former scope.
        with self.workspace._lock:
            repository.validate_source_scope_locked(receipt)
        return receipt

    def queue_full_text_synthesis(self, matter, actor_id, run_id, request_key, *, expected_snapshot=None):
        if not self.generator.available:
            raise WorkspaceProblem("Automatic synthesis is unavailable. Saved findings and manual source review remain available.")
        service = self._full_text_synthesis_service(matter)
        with self.source_store(matter).mutation_guard():
            prepared = service.prepare(matter.matter_id, actor_id, run_id)
            receipt = self._validate_full_text_synthesis_sources(matter, prepared)
            if expected_snapshot is not None and expected_snapshot != receipt["snapshot_digest"]:
                raise WorkspaceProblem("This review or its human decisions changed after the page opened. Reload the terminal review before synthesizing.")
            return self.workspace.queue_research_job(matter.matter_id, actor_id,
                receipt["question"], receipt["title"], request_key, receipt["source_set_id"],
                initial_plan={"full_text_synthesis_version": 1, "synthesis_version": 1,
                              "run_id": run_id, "input_digest": receipt["input_digest"]},
                initial_result=prepared,
                validate_locked=lambda: service.repository.validate_locked(matter.matter_id, actor_id, receipt))

    def _process_full_text_synthesis(self, job, cancelled):
        from .synthesis_input import validate_job_input, input_notice
        from .synthesis_receipts import synthesis_answer
        matter = self._matter_by_id(job.matter_id)
        service = self._full_text_synthesis_service(matter)
        prepared = dict(job.result)
        receipt = validate_job_input(job, prepared)

        def validate_locked():
            service.repository.validate_locked(job.matter_id, job.actor_id, receipt)

        def boundary():
            if cancelled():
                raise WorkflowFailure("Research cancelled.")
            with self.source_store(matter).mutation_guard():
                self._validate_full_text_synthesis_sources(matter, prepared)
                with self.workspace._lock, self.workspace.connection:
                    self.workspace.connection.execute("BEGIN IMMEDIATE")
                    self.workspace._validate_research_attempt_locked(job)
                    validate_locked()

        def checkpoint(state):
            with self.source_store(matter).mutation_guard():
                self._validate_full_text_synthesis_sources(matter, prepared)
                self.workspace.checkpoint_research_job(job.job_id,
                    {**prepared, "hierarchical_synthesis": state}, expected_job=job,
                    validate_locked=validate_locked)

        with generation_matter_scope(self.workspace, job.matter_id):
            state = service.run(job.question, prepared, checkpoint, boundary,
                                prepared.get("hierarchical_synthesis"))
        answer = synthesis_answer(state, prepared["evidence"])
        payload = self._noted_answer_payload(answer, {f"S{number}": self._workflow_citation(source)
            for number, source in enumerate(prepared["evidence"], 1)})
        boundary()
        return {**prepared, "hierarchical_synthesis": state,
                "summary": answer.text, "answer": payload, "stop_reason": state["stop_reason"],
                "coverage": {"scope": "full_text_run", "search_pass_count": 0,
                    "candidate_passage_count": receipt["counts"]["candidate_findings"],
                    "evidence_passage_count": len(prepared["evidence"]),
                    "evidence_source_count": len({source["document_id"] for source in prepared["evidence"]}),
                    "notice": input_notice(receipt)}}

    def _process_review_decision(
        self,
        run: ReviewRunRecord,
        decision: ReviewDecisionRecord,
        cancelled: Callable[[], bool],
    ) -> ReviewDecisionResult:
        def authorize():
            try:
                self.workspace.membership(run.matter_id, run.actor_id)
            except KeyError as exc:
                raise WorkflowFailure("Access to this matter was removed during the every-source check.") from exc

        authorize()
        if cancelled():
            raise WorkflowFailure("Review cancelled.")
        from .full_text_review import process_text_source
        if FullTextReviewLedger(self.workspace).enabled(run.run_id):
            return process_text_source(self, run, decision, cancelled)

        matter = self._matter_by_id(run.matter_id)
        criterion = self.workspace.review_criterion(matter.matter_id, run.criterion_id)
        version = self.workspace.review_criterion_version(matter.matter_id, run.criterion_version_id)
        query = " ".join(filter(None, (
            criterion.title, version.instructions, version.include_guidance,
        )))[:MAX_SEARCH_CHARS]

        def classify(passages):
            packet = tuple(
                EvidenceItem(
                    identifier, citation.source_name, citation.location, citation.excerpt[:6_000],
                    citation.evidence_kind, document_id=citation.document_id,
                )
                for identifier, citation in passages.items()
            )
            with generation_matter_scope(self.workspace, run.matter_id):
                return self.generator.classify_source(
                    criterion=version.instructions,
                    include_guidance=version.include_guidance,
                    exclude_guidance=version.exclude_guidance,
                    evidence=packet,
                )

        return review_passages(
            decision, authorize=authorize, cancelled=cancelled,
            current=lambda: source_is_current(
                decision, read_document=self.source_store(matter).get,
                content_basis=self._document_content_basis,
            ),
            retrieve=lambda: self.search(
                matter, query, limit=12, document_ids=frozenset({decision.document_id}),
            ),
            resolve=lambda item: self._current_workflow_citation(matter, item),
            classify=classify, serialize=self._workflow_citation_payload,
        )

    def _record_review_decision(
        self,
        run: ReviewRunRecord,
        decision: ReviewDecisionRecord,
        result: ReviewDecisionResult,
    ) -> ReviewRunRecord:
        matter = self._matter_by_id(run.matter_id)
        with self.source_store(matter).mutation_guard():
            try:
                if FullTextReviewLedger(self.workspace).enabled(run.run_id):
                    from .full_text_review import validate_text_citations
                    validate_text_citations(self, matter, result.citations,
                        source_basis_digests={decision.document_id: decision.source_basis_digest},
                        source_versions={decision.document_id: decision.source_version_id})
                else:
                    exact_citations = tuple(
                        self._workflow_citation(citation)
                        for citation in result.citations
                    )
                    if any(
                        self._current_workflow_citation(matter, citation) is None
                        for citation in exact_citations
                    ):
                        raise WorkflowFailure(
                            "The frozen source changed before its decision could be saved."
                        )
                    self._assert_current_payload_support(
                        matter,
                        result.citations,
                        failure=WorkflowFailure,
                        message="The frozen source changed before its decision could be saved.",
                    )
            except (WorkflowFailure, WorkspaceProblem, KeyError, TypeError, ValueError):
                result = changed_source()
            return self.workspace.record_review_decision(
                run.run_id,
                decision.document_id,
                decision=result.decision,
                rationale=result.rationale,
                citations=result.citations,
                error_message=result.error_message,
                expected_attempt=run.attempts,
            )

    def _finish_review_run(self, run: ReviewRunRecord) -> ReviewRunRecord:
        matter = self._matter_by_id(run.matter_id)
        text_mode = FullTextReviewLedger(self.workspace).enabled(run.run_id)
        with self.source_store(matter).mutation_guard():
            after_ordinal = 0
            while True:
                decisions = self.workspace.review_decisions_for_export(
                    run.matter_id,
                    run.actor_id,
                    run.run_id,
                    limit=1_000,
                    after_ordinal=after_ordinal,
                )
                if not decisions:
                    break
                for decision in decisions:
                    citations_current = source_is_current(
                        decision, read_document=self.source_store(matter).get,
                        content_basis=None if text_mode else self._document_content_basis,
                    )
                    if citations_current:
                        try:
                            if text_mode:
                                from .full_text_review import validate_text_citations
                                validate_text_citations(self, matter, decision.citations,
                                    source_basis_digests={decision.document_id: decision.source_basis_digest},
                                    source_versions={decision.document_id: decision.source_version_id})
                            else:
                                citations_current = all(
                                    self._current_workflow_citation(
                                        matter, self._workflow_citation(value)
                                    )
                                    is not None
                                    for value in decision.citations
                                )
                        except (KeyError, TypeError, ValueError, WorkflowFailure, WorkspaceProblem):
                            citations_current = False
                    if not citations_current:
                        text_ledger = FullTextReviewLedger(self.workspace)
                        if text_ledger.enabled(run.run_id):
                            text_ledger.invalidate(run, decision.document_id)
                        self.workspace.mark_review_decision_source_changed(
                            run.run_id, decision.document_id, expected_attempt=run.attempts
                        )
                after_ordinal = decisions[-1].ordinal
            return self.workspace.finish_review_run(run.run_id, expected_attempt=run.attempts)

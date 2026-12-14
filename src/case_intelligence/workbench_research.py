"""Citation receipts, restart checkpoints and saved research over authorized originals."""
from __future__ import annotations

from .generation_matter import generation_matter_scope
from .review_budget import DEFAULT_REVIEW_BUDGET, ReviewBudget
from .investigation_planner import PLANNER_VERSION, propose_searches
from .search_proposals import initial_query, query_key, validate_proposal
from time import monotonic
from dataclasses import replace
from typing import Callable, Mapping, Sequence
from .answer_queries import MAX_SEARCH_CHARS
from .generation import EvidenceItem, GenerationGroundingRejected
from .pilot_uploads import PilotStore
from .retrieval_input import RetrievalUnavailable
from .review_ranking import (
    classify_question, modality_coverage, research_step_question, research_synthesis_question,
)
from .store_records import MatterRecord, ResearchJobRecord, WorkspaceProblem, is_full_text_synthesis
from .workflow_jobs import WorkflowFailure
from .export_contracts import ExportProblem
from .research_exports import validate_research_basis
from .workbench_views import WorkbenchCitation


RESEARCH_COVERAGE_NOTICE = (
    "This investigation is limited to selected search passages; it did not check every source. "
    "Use Check every source for a document-by-document task."
)


class ResearchActions:
    @staticmethod
    def _workflow_citation_payload(citation: WorkbenchCitation) -> dict[str, object]:
        """Persist enough locator state to validate and reopen derived work product."""

        payload: dict[str, object] = {
            "source_name": citation.source_name,
            "location": citation.location,
            "excerpt": citation.excerpt,
            "href": citation.href,
            "support_token": citation.support_token,
            "matter_id": citation.matter_id,
            "document_id": citation.document_id,
            "source_version_id": citation.source_version_id,
            "excerpt_digest": citation.excerpt_digest,
            "chunk_id": citation.chunk_id,
            "unit_number": citation.unit_number,
            "line_start": citation.line_start,
            "line_end": citation.line_end,
            "evidence_kind": citation.evidence_kind,
        }
        if citation.bates_label:
            payload["bates_label"] = citation.bates_label
        return payload

    @staticmethod
    def _workflow_citation(value: Mapping[str, object]) -> WorkbenchCitation:
        return WorkbenchCitation(
            str(value["source_name"]),
            str(value["location"]),
            str(value["excerpt"]),
            str(value["href"]),
            str(value["support_token"]),
            str(value["matter_id"]),
            str(value["document_id"]),
            str(value["source_version_id"]),
            str(value["excerpt_digest"]),
            str(value["chunk_id"]),
            int(value["unit_number"]),
            int(value["line_start"]) if value.get("line_start") is not None else None,
            int(value["line_end"]) if value.get("line_end") is not None else None,
            str(value["evidence_kind"]),
            str(value.get("bates_label") or ""),
        )

    def _current_workflow_citation(
        self, matter: MatterRecord, citation: WorkbenchCitation, store: PilotStore | None = None
    ) -> WorkbenchCitation | None:
        """Re-resolve a checkpoint citation against the current source version."""

        if citation.matter_id != matter.matter_id:
            return None
        try:
            document = (store if store is not None else self.source_store(matter)).get(citation.document_id)
        except KeyError:
            return None
        if document.version_id != citation.source_version_id:
            return None
        if citation.chunk_id.startswith("img-p"):
            from .workbench_assistant_vision import current_visual_workflow_citation
            return current_visual_workflow_citation(self, matter, document, citation, store)
        if citation.chunk_id.startswith("attachment-"):
            from .workbench_assistant_search import current_attachment_workflow_citation
            return current_attachment_workflow_citation(self, matter, document, citation, store)
        if document.state != "ready":
            return None
        for ordinal, unit in enumerate(document.iter_parsed_units(), 1):
            if (
                unit.number != citation.unit_number
                or unit.text != citation.excerpt
                or unit.excerpt_digest != citation.excerpt_digest
                or unit.line_start != citation.line_start
                or unit.line_end != citation.line_end
            ):
                continue
            candidate = self._candidate(matter, document, unit, ordinal)
            current = self._citation(matter, candidate, store)
            if (
                citation.support_token in self._support_tokens(candidate)
                and current.chunk_id == citation.chunk_id
                and current.evidence_kind == citation.evidence_kind
            ):
                play = "&play=1" if current.evidence_kind == "transcript" else ""
                href = f"/matters/{matter.slug}?support={citation.support_token}{play}#support-pane"
                return replace(current, support_token=citation.support_token, href=href)
        return None

    def _research_checkpoint_stale(self, matter: MatterRecord, job: ResearchJobRecord, store: PilotStore | None = None) -> bool:
        """Use one source and locator predicate for display and recovery admission."""
        if is_full_text_synthesis(job.plan, job.result):
            try:
                from .synthesis_input import validate_job_input
                validate_job_input(job)
                with self.source_store(matter).mutation_guard():
                    self._validate_full_text_synthesis_sources(matter, job.result)
                    if job.state != "succeeded":
                        service = self._full_text_synthesis_service(matter)
                        with self.workspace._lock, self.workspace.connection:
                            self.workspace.connection.execute("BEGIN")
                            service.repository.validate_locked(job.matter_id, job.actor_id,
                                job.result["full_text_synthesis_input"])
                return False
            except (KeyError, ValueError, TypeError, WorkspaceProblem, WorkflowFailure):
                return True
        if job.plan.get("planner_version") != PLANNER_VERSION:
            return False
        try:
            if job.result.get("passes") and job.result.get("retrieval_source_fingerprint") != self.workspace.source_availability_fingerprint(matter.matter_id, job.source_set_id):
                return True
            return any(self._current_workflow_citation(matter, self._workflow_citation(value), store) is None
                       for value in job.result.get("evidence", []))
        except (KeyError, TypeError, ValueError):
            return True

    def _validated_research_citations(
        self,
        matter: MatterRecord,
        citations: Sequence[WorkbenchCitation],
    ) -> list[WorkbenchCitation]:
        """Fail a bounded run rather than save evidence whose source changed."""

        current: list[WorkbenchCitation] = []
        for citation in citations:
            resolved = self._current_workflow_citation(matter, citation)
            if resolved is None:
                raise WorkflowFailure(
                    "A source changed while this investigation was working. Retry it to use the current source."
                )
            current.append(resolved)
        return current

    def _finish_research_job(
        self, job: ResearchJobRecord, result: Mapping[str, object]
    ) -> ResearchJobRecord:
        matter = self._matter_by_id(job.matter_id)
        if is_full_text_synthesis(job.plan, job.result) or is_full_text_synthesis(job.plan, result):
            service = self._full_text_synthesis_service(matter)
            validate_research_basis(matter, replace(job, result=result))
            with self.source_store(matter).mutation_guard():
                self._validate_full_text_synthesis_sources(matter, result)
                return self.workspace.finish_research_job(job.job_id, result, expected_job=job,
                    validate_locked=lambda: service.repository.validate_locked(
                        job.matter_id, job.actor_id, result["full_text_synthesis_input"]))
        if result.get("hierarchical_synthesis") is not None:
            current_job = self.workspace.research_job(job.matter_id, job.actor_id, job.job_id)
            try:
                validate_research_basis(matter, replace(current_job, result=result))
            except ExportProblem as exc:
                raise WorkflowFailure("The synthesis checkpoint could not be verified.") from exc
        with self.source_store(matter).mutation_guard():
            raw_evidence = result.get("evidence")
            if not isinstance(raw_evidence, list):
                raise WorkflowFailure(
                    "The investigation evidence ledger could not be verified. Retry the investigation."
                )
            try:
                exact_citations = tuple(
                    self._workflow_citation(value)
                    for value in raw_evidence
                    if isinstance(value, Mapping)
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise WorkflowFailure(
                    "The investigation evidence ledger could not be verified. Retry the investigation."
                ) from exc
            if len(exact_citations) != len(raw_evidence) or any(
                self._current_workflow_citation(matter, citation) is None
                for citation in exact_citations
            ):
                raise WorkflowFailure(
                    "A source changed before this investigation could be saved. Retry it to use the current source."
                )
            self._assert_current_payload_support(
                matter,
                result,
                failure=WorkflowFailure,
                message=(
                    "A source changed before this investigation could be saved. "
                    "Retry it to use the current source."
                ),
            )
            with self.workspace._lock:
                prepared = dict(result)
                fingerprint = prepared.pop("_retrieval_source_fingerprint", None)
                if isinstance(fingerprint, str):
                    _, coverage = self._completion_source_coverage(matter,
                        {"source_fingerprint": fingerprint, "source_set_id": job.source_set_id or ""})
                    coverage["notice"] = " ".join(part for part in (
                        str(coverage["notice"]), RESEARCH_COVERAGE_NOTICE,
                    ) if part)
                    prepared["coverage"] = {**dict(prepared.get("coverage", {})), **coverage}
                return self.workspace.finish_research_job(job.job_id, prepared)

    @staticmethod
    def _research_plan(question: str, title: str) -> dict[str, object]:
        """Create a bounded, explainable search plan without inventing case facts."""

        base = " ".join(question.split())
        return {
            "title": title,
            "objective": base,
            "queries": [initial_query(question)],
            "planner_version": PLANNER_VERSION,
            "synthesis_version": 1,
            "method": "Source-backed identifier, date, name, and phrase follow-ups; bounded retrieval and generated synthesis for source review.",
        }

    def _process_research_job(
        self, job: ResearchJobRecord, cancelled: Callable[[], bool]
    ) -> Mapping[str, object]:
        if is_full_text_synthesis(job.plan, job.result):
            return self._process_full_text_synthesis(job, cancelled)
        try:
            self.workspace.membership(job.matter_id, job.actor_id)
        except KeyError as exc:
            raise WorkflowFailure(
                "Access to this matter was removed before research began."
            ) from exc
        matter = self._matter_by_id(job.matter_id)
        readiness = self.workspace.matter_readiness(matter.matter_id)
        if not readiness.can_query:
            raise WorkflowFailure(
                "No source is searchable for this research run. Finish active preparation or resolve a source issue, then retry."
            )
        scoped_document_ids, retrieval_boundary = self._answer_source_boundary(matter, job.source_set_id)
        if scoped_document_ids is not None and not scoped_document_ids:
            raise WorkflowFailure("The selected source set is empty.")

        plan = dict(job.plan) if job.plan else self._research_plan(job.question, job.title)
        raw_queries = plan.get("queries")
        queries = tuple(
            str(item).strip()[:MAX_SEARCH_CHARS]
            for item in raw_queries
            if isinstance(item, str) and item.strip()
        ) if isinstance(raw_queries, list) else ()
        if not queries:
            plan = self._research_plan(job.question, job.title)
            queries = tuple(str(item) for item in plan["queries"])
        adaptive = plan.get("planner_version") == PLANNER_VERSION
        budget = ReviewBudget(**plan["budget"]["effective"]) if adaptive and "budget" in plan else DEFAULT_REVIEW_BUDGET
        if len(queries) > budget.passes:
            raise WorkflowFailure("This investigation exceeds its approved review budget. Start a new investigation.")
        plan["budget"] = budget.metadata()
        total_steps = budget.passes + 2 if adaptive else len(queries) + 2
        if not job.plan or job.total_steps != total_steps or "budget" not in job.plan:
            self.workspace.set_research_plan(job.job_id, plan, total_steps)

        checkpoint = dict(job.result) if job.result else {}
        saved_synthesis = checkpoint.get("hierarchical_synthesis")
        passes = [dict(item) for item in checkpoint.get("passes", []) if isinstance(item, dict)]
        discarded_passes = int(checkpoint.get("discarded_passes", 0)) if adaptive else 0
        elapsed_before = float(checkpoint.get("search_elapsed_seconds", 0))
        evidence_values = [
            dict(item) for item in checkpoint.get("evidence", []) if isinstance(item, dict)
        ]
        citations: list[WorkbenchCitation] = []
        seen_tokens: set[str] = set()
        checkpoint_stale = bool(passes and "budget" not in checkpoint)
        for value in evidence_values:
            try:
                checkpoint_citation = self._workflow_citation(value)
            except (KeyError, TypeError, ValueError):
                checkpoint_stale = True
                continue
            citation = self._current_workflow_citation(matter, checkpoint_citation)
            if citation is None:
                checkpoint_stale = True
                continue
            if citation.support_token in seen_tokens:
                checkpoint_stale = True
                continue
            citations.append(citation)
            seen_tokens.add(citation.support_token)
        candidate_count = int(checkpoint.get("candidate_count", 0) or 0)
        lifetime_candidates = int(checkpoint.get("lifetime_candidate_count", candidate_count))
        lifetime_documents = set(checkpoint.get("lifetime_candidate_document_ids", checkpoint.get("candidate_document_ids", [])))
        analyzed_units = int(checkpoint.get("lifetime_analyzed_units", sum(int(item.get("analyzed_units", 0)) for item in passes)))
        truncated_chars = int((checkpoint.get("budget") or {}).get("counts", {}).get("truncated_chars", 0))
        saved_fingerprint = checkpoint.get("retrieval_source_fingerprint")
        current_fingerprint = retrieval_boundary.get("source_fingerprint") or self.workspace.source_availability_fingerprint(matter.matter_id)
        if passes and saved_fingerprint != current_fingerprint:
            checkpoint_stale = True
        if passes and not checkpoint_stale:
            retrieval_boundary["source_fingerprint"] = str(saved_fingerprint)
        if checkpoint_stale:
            if not adaptive and not self.workspace.restart_research_checkpoint(job.job_id):
                raise WorkflowFailure("Research cancelled.")
            # A changed source invalidates both its citation and any saved
            # finding derived from that checkpoint. Restart the bounded search
            # plan rather than synthesizing or displaying stale source text.
            if adaptive:
                discarded_passes += len(passes)
            passes = []
            citations = []
            seen_tokens = set()
            candidate_count = 0
        if checkpoint_stale and adaptive:
            checkpoint = {}
        pending = list(checkpoint.get("pending_searches", [])) if adaptive else []
        if adaptive:
            source_text = {item.support_token: item.excerpt for item in citations}
            pending = [proposal for item in pending[:40] if (proposal := validate_proposal(item, source_text))]
            searched = {query_key(str(item.get("query", ""))) for item in passes}
            deduplicated = []
            for proposal in pending:
                key = query_key(proposal["query"])
                if key not in searched:
                    deduplicated.append(proposal)
                    searched.add(key)
            pending = deduplicated
        started_search = monotonic()
        stop_reason = checkpoint.get("search_stop_reason") or "completed_bounded_plan"
        seed_search_pending = bool(checkpoint.get("seed_search_pending", not passes)) if adaptive else False
        no_new_count = int(checkpoint.get("no_new_count", 0)) if not checkpoint_stale else 0
        candidate_documents = set(checkpoint.get("candidate_document_ids", [])) if not checkpoint_stale else set()

        def packet_for(evidence):
            nonlocal truncated_chars
            excerpts, omitted = budget.bound_excerpts(tuple(citation.excerpt for citation in evidence.values()))
            truncated_chars += omitted
            return tuple(
                EvidenceItem(identifier, citation.source_name, citation.location,
                             excerpt, citation.evidence_kind, document_id=citation.document_id)
                for (identifier, citation), excerpt in zip(evidence.items(), excerpts, strict=True)
                if excerpt
            )

        def accounting(synthesis_inputs=0, stop_reason="running"):
            value = budget.metadata(completed_passes=len(passes) + discarded_passes,
                                    discarded_passes=discarded_passes, candidate_occurrences=lifetime_candidates,
                                    unique_evidence=len(citations), synthesis_inputs=synthesis_inputs,
                                    truncated_chars=truncated_chars,
                                    candidate_sources=len(lifetime_documents), analyzed_unit_occurrences=analyzed_units,
                                    unavailable_sources=max(0, readiness.total_count - readiness.searchable_count))
            value["stop_reason"] = stop_reason
            return value

        intent = classify_question(job.question)

        if checkpoint_stale and adaptive:
            # Losing stale findings must not refund the resources already spent,
            # even if recovery is interrupted before its next search completes.
            checkpoint = {
                **({"hierarchical_synthesis": saved_synthesis} if saved_synthesis else {}),
                "budget": accounting(), "passes": [], "evidence": [],
                "pending_searches": [], "discarded_passes": discarded_passes,
                "search_elapsed_seconds": elapsed_before,
                "lifetime_candidate_count": lifetime_candidates,
                "lifetime_candidate_document_ids": sorted(lifetime_documents),
                "lifetime_analyzed_units": analyzed_units,
                "seed_search_pending": True,
                "retrieval_source_fingerprint": current_fingerprint,
            }
            if not self.workspace.restart_research_checkpoint(job.job_id, checkpoint=checkpoint):
                raise WorkflowFailure("Research cancelled.")

        while (stop_reason == "completed_bounded_plan"
               and len(passes) + discarded_passes < (budget.passes if adaptive else len(queries))):
            if cancelled():
                raise WorkflowFailure("Research cancelled.")
            # Recheck membership at every tool boundary; the planner cannot expand scope.
            try:
                self.workspace.membership(job.matter_id, job.actor_id)
            except KeyError as exc:
                raise WorkflowFailure("Access to this matter was removed during research.") from exc
            if elapsed_before + monotonic() - started_search >= budget.search_seconds:
                stop_reason = "time_budget"
                break
            if adaptive and no_new_count >= 2:
                stop_reason = "no_new_evidence"
                break
            if adaptive and len(citations) >= budget.unique_evidence:
                stop_reason = "evidence_budget"
                break
            if adaptive:
                citations = self._validated_research_citations(matter, citations)
            proposal = None
            if not adaptive:
                query = queries[len(passes)]
            elif seed_search_pending:
                query = queries[0]
            elif pending:
                proposal = pending.pop(0)
                query = proposal["query"]
            else:
                stop_reason = "queue_exhausted"
                break
            index = len(passes) + 1
            retrieval_available = True
            try:
                found = self._answer_search(
                    matter,
                    job.question,
                    query,
                    document_ids=scoped_document_ids,
                    expand_broad_summary=False,
                    primary_limit=budget.primary_candidates,
                    retrieval_boundary=retrieval_boundary,
                )
            except RetrievalUnavailable:
                retrieval_available = False
                found = ()
            if adaptive and seed_search_pending and retrieval_available:
                seed_search_pending = False
            # Answer retrieval has already deduplicated primary and modality
            # results. Selection may also inspect neighboring transcript units;
            # account for those exact candidates before admission or truncation.
            candidates = list(found)

            def record_candidate(candidate: WorkbenchCitation, candidates=candidates) -> None:
                if all(item.support_token != candidate.support_token for item in candidates):
                    candidates.append(candidate)

            selectable = tuple(item for item in found if item.support_token not in seen_tokens) if adaptive else found
            selected = self._answer_evidence_citations(
                matter,
                selectable,
                maximum=budget.selected_per_pass,
                required_kinds=intent.required_evidence_kinds,
                candidate_callback=record_candidate,
            )
            found = tuple(candidates)
            candidate_count += len(found)
            lifetime_candidates += len(found)
            candidate_documents.update(item.document_id for item in found)
            lifetime_documents.update(item.document_id for item in found)
            new_selected = [item for item in selected if item.support_token not in seen_tokens]
            if adaptive:
                selected = new_selected[:max(0, budget.unique_evidence - len(citations))]
            new_selected = []
            for citation in selected:
                if citation.support_token not in seen_tokens and len(citations) < budget.unique_evidence:
                    citations.append(citation)
                    seen_tokens.add(citation.support_token)
                    new_selected.append(citation)
            evidence = {f"S{ordinal}": citation for ordinal, citation in enumerate(selected, 1)}
            packet = packet_for(evidence)
            if packet:
                try:
                    with generation_matter_scope(self.workspace, job.matter_id):
                        answer = self.generator.answer(
                            research_step_question(job.question, query),
                            packet,
                        )
                    payload = self._noted_answer_payload(answer, evidence)
                    pass_shape = modality_coverage(
                        job.question,
                        evidence,
                        answer.used_evidence_ids,
                    )
                    if pass_shape:
                        payload["modality_coverage"] = pass_shape
                    pass_result = {
                        "query": query,
                        "status": "supported" if answer.answerable else "gap",
                        "text": answer.text,
                        "answer": payload,
                        "candidate_passages": len(found),
                        "candidate_sources": len({item.document_id for item in found}),
                    }
                except GenerationGroundingRejected:
                    rejected_answer = self._verification_abstention()
                    pass_result = {
                        "query": query,
                        "status": "needs_review",
                        "text": rejected_answer.text,
                        "answer": self._noted_answer_payload(rejected_answer, evidence),
                        "candidate_passages": len(found),
                        "candidate_sources": len({item.document_id for item in found}),
                    }
            else:
                pass_result = {
                    "query": query,
                    "status": "duplicate" if found else "gap",
                    "text": "No new passage was selected from this search." if found else "No searchable passage matched this part of the research plan.",
                    "candidate_passages": len(found),
                    "candidate_sources": len({item.document_id for item in found}),
                }
                if not retrieval_available:
                    pass_result.update(
                        status="retrieval_unavailable",
                        text="Retrieval was unavailable; this search does not establish zero hits.",
                    )
            analyzed_units += len(packet)
            pass_result["hit_count"] = len(found) if retrieval_available else None
            pass_result["retrieval_outcome"] = (
                "unavailable" if not retrieval_available else
                "zero_hits" if not found else
                "no_new_evidence" if not new_selected else "new_evidence"
            )
            pass_result["selected_passages"] = len(selected)
            pass_result["analyzed_units"] = len(packet)
            pass_result["reason"] = proposal["reason"] if proposal else "Initial reviewer question."
            pass_result["motivating_support_token"] = proposal["support_token"] if proposal else ""
            pass_result["anchor"] = proposal["anchor"] if proposal else ""
            pass_result["new_evidence"] = len(new_selected)
            passes.append(pass_result)
            if adaptive:
                pending.extend(propose_searches(selected, [item["query"] for item in passes], pending))
                if retrieval_available:
                    no_new_count = no_new_count + 1 if not new_selected else 0
            checkpoint = {
                **({"hierarchical_synthesis": saved_synthesis} if saved_synthesis else {}),
                "pending_searches": pending,
                "seed_search_pending": seed_search_pending,
                "lifetime_candidate_count": lifetime_candidates,
                "lifetime_candidate_document_ids": sorted(lifetime_documents),
                "lifetime_analyzed_units": analyzed_units,
                "no_new_count": no_new_count,
                "discarded_passes": discarded_passes,
                "search_elapsed_seconds": elapsed_before + monotonic() - started_search,
                "candidate_document_ids": sorted(candidate_documents),
                "budget": accounting(),
                "passes": passes,
                "evidence": [self._workflow_citation_payload(item) for item in citations],
                "candidate_count": candidate_count,
                "retrieval_source_fingerprint": retrieval_boundary.get("source_fingerprint", ""),
            }
            self.workspace.checkpoint_research_job(job.job_id, checkpoint)
            if not self.workspace.update_research_progress(
                job.job_id,
                stage="searching",
                message=f"Completed evidence pass {index:,} of {budget.passes if adaptive else len(queries):,}; {candidate_count:,} candidate occurrences, {len(citations):,} unique selected passages.",
                completed_steps=index + discarded_passes,
                candidate_count=candidate_count,
                evidence_count=len(citations),
            ):
                raise WorkflowFailure("Research cancelled.")

            if adaptive and no_new_count >= 2:
                stop_reason = "no_new_evidence"
                break
        if adaptive and stop_reason == "completed_bounded_plan":
            stop_reason = "pass_budget" if len(passes) + discarded_passes >= budget.passes else "queue_exhausted"

        if adaptive and seed_search_pending:
            raise WorkflowFailure("Initial retrieval remains unavailable. Resume investigation, or add search budget if its passes are exhausted.")
        if adaptive:
            checkpoint = {**checkpoint, "search_stop_reason": stop_reason,
                          "budget": accounting(stop_reason=stop_reason)}
            self.workspace.checkpoint_research_job(job.job_id, checkpoint)
        if cancelled():
            raise WorkflowFailure("Research cancelled.")
        citations = self._validated_research_citations(matter, citations)
        hierarchy = None
        if plan.get("synthesis_version") == 1:
            from .hierarchical_synthesis import run_synthesis
            from .synthesis_receipts import synthesis_answer

            def synthesis_boundary():
                if cancelled():
                    raise WorkflowFailure("Research cancelled.")
                self.workspace.membership(job.matter_id, job.actor_id)
                self._validated_research_citations(matter, citations)
                if job.source_set_id:
                    current_scope = self.workspace.source_set_document_ids(matter.matter_id, job.source_set_id)
                    if any(citation.document_id not in current_scope for citation in citations):
                        raise WorkflowFailure("Cited sources left the selected set during synthesis. Rebuild the investigation.")
                # Late additions do not invalidate already verified originals.
                # The existing completion coverage receipt discloses availability
                # changes; newly added material is not silently synthesized.

            def save_synthesis(value):
                nonlocal checkpoint
                synthesis_boundary()
                checkpoint = {**checkpoint, "hierarchical_synthesis": value}
                self.workspace.checkpoint_research_job(job.job_id, checkpoint)
                self.workspace.update_research_progress(
                    job.job_id, stage="synthesizing",
                    message=f"Saved {len(value['issue'])} issue groups and {len(value['matter'])} matter sections; {value['requests_spent']} generation requests charged.",
                    completed_steps=total_steps - 1, candidate_count=candidate_count,
                    evidence_count=len(citations))

            with generation_matter_scope(self.workspace, job.matter_id):
                hierarchy = run_synthesis(job.question, passes,
                    [self._workflow_citation_payload(item) for item in citations],
                    self.generator, save_synthesis, synthesis_boundary, saved_synthesis)
            final_citations = citations
            final_evidence = {f"S{ordinal}": citation for ordinal, citation in enumerate(citations, 1)}
            final_packet = tuple(dict.fromkeys(token for node in hierarchy["issue"]
                                               for token in node["support_tokens"]))  # Committed group inputs.
            final_answer = synthesis_answer(hierarchy, [self._workflow_citation_payload(item) for item in citations])
        else:
            final_citations = self._answer_evidence_citations(
                matter,
                citations,
                maximum=budget.synthesis_inputs,
                required_kinds=intent.required_evidence_kinds,
            )
            self.workspace.update_research_progress(
                job.job_id,
                stage="synthesizing",
                message="Synthesizing findings from the cross-source evidence ledger.",
                completed_steps=total_steps - 1,
                candidate_count=candidate_count,
                evidence_count=len(citations),
            )
            final_evidence = {
                f"S{ordinal}": citation for ordinal, citation in enumerate(final_citations, 1)
            }
            final_packet = packet_for(final_evidence)
            if adaptive:
                checkpoint = {**checkpoint, "budget": accounting(len(final_packet), stop_reason)}
                self.workspace.checkpoint_research_job(job.job_id, checkpoint)
            try:
                with generation_matter_scope(self.workspace, job.matter_id):
                    final_answer = self.generator.answer(
                        research_synthesis_question(job.question),
                        final_packet,
                    )
            except GenerationGroundingRejected:
                final_answer = self._verification_abstention()
        if cancelled():
            raise WorkflowFailure("Research cancelled.")
        # Generation can take long enough for a source to be replaced. Resolve
        # every saved locator again immediately before the result is returned
        # to the coordinator for transactional completion.
        citations = self._validated_research_citations(matter, citations)
        final_citations = self._validated_research_citations(
            matter, final_citations
        )
        final_evidence = {
            f"S{ordinal}": citation
            for ordinal, citation in enumerate(final_citations, 1)
        }
        self.workspace.update_research_progress(
            job.job_id,
            stage="verifying",
            message="Citation references checked. Saving the evidence and coverage ledger; generated meaning still needs human review.",
            completed_steps=total_steps,
            candidate_count=candidate_count,
            evidence_count=len(citations),
        )
        gaps = [
            {"query": item.get("query", ""), "note": item.get("text", "")}
            for item in passes
            if item.get("status") != "supported"
        ]
        final_answer_payload = self._noted_answer_payload(final_answer, final_evidence)
        evidence_shape = modality_coverage(
            job.question,
            final_evidence,
            final_answer.used_evidence_ids,
        )
        if evidence_shape:
            final_answer_payload["modality_coverage"] = evidence_shape
        # Retrieval passes use the live index, which can gain sources while
        # an investigation runs. Describe current availability and disclose
        # availability changes since the first retrieval pass separately.
        readiness, coverage = self._completion_source_coverage(matter, retrieval_boundary)
        coverage["notice"] = " ".join(part for part in (
            str(coverage["notice"]),
            RESEARCH_COVERAGE_NOTICE,
        ) if part)
        return {
            "_retrieval_source_fingerprint": retrieval_boundary.get("source_fingerprint", ""),
            "budget": accounting(len(final_packet), stop_reason),
            "stop_reason": stop_reason,
            "pending_searches": pending,
            "seed_search_pending": seed_search_pending,
            "search_stop_reason": stop_reason,
            "lifetime_candidate_count": lifetime_candidates,
            "lifetime_candidate_document_ids": sorted(lifetime_documents),
            "lifetime_analyzed_units": analyzed_units,
            "no_new_count": no_new_count,
            "discarded_passes": discarded_passes,
            "search_elapsed_seconds": checkpoint.get("search_elapsed_seconds", elapsed_before),
            "candidate_count": candidate_count,
            "candidate_document_ids": sorted(candidate_documents),
            "retrieval_source_fingerprint": retrieval_boundary.get("source_fingerprint", ""),
            **({"hierarchical_synthesis": hierarchy} if hierarchy is not None else {}),
            "summary": final_answer.text,
            "answer": final_answer_payload,
            "passes": passes,
            "evidence": [self._workflow_citation_payload(item) for item in citations],
            "gaps": gaps,
            "coverage": {
                **coverage,
                "search_pass_count": len(passes),
                "candidate_passage_count": candidate_count,
                "evidence_passage_count": len(citations),
                "evidence_source_count": len({item.document_id for item in citations}),
                "scope": "source_set" if job.source_set_id else "all_searchable_sources",
            },
        }

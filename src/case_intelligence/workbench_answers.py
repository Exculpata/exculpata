"""Focused answers, context selection, grounded claims and final authorization."""
from __future__ import annotations

from .generation_errors import GenerationApprovalRequired
from .generation_matter import generation_matter_scope
import re
from typing import Callable, Mapping, Sequence
from .answer_jobs import AnswerJobFailure, AnswerResult
from .answer_queries import append_notebook_query, contextual_query
from .answer_presentation import REJECTED_ANSWER_NOTICE
from .answer_evidence import answer_evidence_packet, disclose_evidence_windows
from .generation import (
    GenerationGroundingRejected, GenerationRejected, GenerationUnavailable, VerifiedAnswer,
)
from .retrieval_input import RetrievalUnavailable
from .review_ranking import classify_question, modality_coverage
from .store_records import (
    AnswerJobRecord, ConversationRecord, MatterReadinessRecord, MatterRecord, MessageRecord,
    WorkspaceProblem,
)
from .workbench_views import WorkbenchCitation


_COLLECTION_WIDE_QUESTION = re.compile(
    r"\b(?:all|each|every|complete|comprehensive|entire|exhaustive)\b.{0,80}"
    r"\b(?:document|documents|record|records|source|sources|mention|mentions|"
    r"reference|references|chronology|timeline|list)\b|"
    r"\b(?:list|identify|find|show)\s+(?:me\s+)?(?:all|each|every)\b|"
    r"\b(?:complete|comprehensive|full)\s+(?:chronology|timeline|list|account)\b",
    re.IGNORECASE,
)

MAX_QUESTION_CHARS = 2_000

ANSWER_STAGE_LABELS = {
    "queued": "Waiting in the answer queue",
    "retrieving": "Finding relevant support",
    "reranking": "Prioritizing support",
    "generating": "Drafting from the best support",
    "verifying": "Checking citations and text",
    "complete": "Answer ready",
    "failed": "Answer needs attention",
    "cancelling": "Cancelling this request",
    "cancelled": "Answer cancelled",
}

ANSWER_STAGE_MESSAGES = {
    "retrieving": "Searching this matter's searchable sources.",
    "reranking": "Comparing matching passages for relevance.",
    "generating": "Drafting only from the selected case support.",
    "repairing": "Rewriting the draft closer to the cited text for consistency checks.",
    "verifying": "Checking citation references and text consistency; meaning still needs human review.",
}

def _focused_answer_scope(
    question: str,
    readiness: MatterReadinessRecord,
    answer: VerifiedAnswer,
    evidence: Mapping[str, "WorkbenchCitation"],
) -> dict[str, object]:
    """Persist what focused RAG did without implying exhaustive review."""

    used = tuple(
        evidence[identifier]
        for identifier in answer.used_evidence_ids
        if identifier in evidence
    )
    cited_sources = len({citation.document_id for citation in used})
    candidate_sources = len(
        {citation.document_id for citation in evidence.values()}
    )
    broad_summary = classify_question(question).broad_summary
    collection_wide = bool(_COLLECTION_WIDE_QUESTION.search(question))
    if collection_wide:
        notice = (
            "This is a focused answer from the highest-ranked passages, not a "
            "document-by-document completeness review. Verify collection-wide "
            "lists, counts, and chronologies with source search and direct review."
        )
        mode = "focused"
    elif broad_summary:
        passage_word = "passage" if len(evidence) == 1 else "passages"
        source_word = "source" if candidate_sources == 1 else "sources"
        searchable_word = "source" if readiness.searchable_count == 1 else "sources"
        source_target = min(3, candidate_sources)
        if source_target >= 2 and cited_sources >= source_target:
            notice = (
                f"This broader orientation sampled {len(evidence):,} top {passage_word} "
                f"across {candidate_sources:,} {source_word} from "
                f"{readiness.searchable_count:,} searchable {searchable_word}. It is not "
                "an every-source review; preparation and retrieval can omit material."
            )
            mode = "broader_orientation"
        else:
            notice = (
                f"This focused result retained support from {cited_sources:,} cited "
                f"source{'s' if cited_sources != 1 else ''} after considering "
                f"{candidate_sources:,}. It is not a reliable matter orientation or an "
                "every-source review; refine the question or review additional sources."
            )
            mode = "focused_orientation"
    else:
        searchable_word = "source" if readiness.searchable_count == 1 else "sources"
        cited_word = "source" if cited_sources == 1 else "sources"
        notice = (
            f"At completion, {readiness.searchable_count:,} {searchable_word} had searchable text. "
            f"This focused answer compared the strongest matching passages and used "
            f"{cited_sources:,} cited {cited_word}; it did not review every source."
        )
        mode = "focused"
    scope = {
        "mode": mode,
        "collection_wide_request": collection_wide,
        "searchable_source_count": readiness.searchable_count,
        "candidate_passage_count": len(evidence),
        "candidate_source_count": candidate_sources,
        "cited_passage_count": len(used),
        "cited_source_count": cited_sources,
        "notice": notice,
    }
    if broad_summary:
        scope["broad_summary_request"] = True
    return scope


class FocusedAnswers:
    @staticmethod
    def _retrieval_question(
        question: str, messages: Sequence[MessageRecord]
    ) -> str:
        return contextual_query(question, messages)

    @staticmethod
    def _notebook_working_context(items: Sequence[object]) -> str:
        lines: list[str] = []
        used = 0
        for item in items:
            title = str(getattr(item, "title", "")).strip()
            body = str(getattr(item, "body", "")).strip()
            date_label = str(getattr(item, "date_label", "")).strip()
            item_type = str(getattr(item, "item_type", "note")).strip()
            status = str(getattr(item, "status", "needs_review")).strip()
            details = " | ".join(value for value in (date_label, body) if value)
            line = f"[{status} {item_type}] {title}{' — ' + details if details else ''}"
            remaining = 12_000 - used
            if remaining <= 0:
                break
            line = line[:remaining]
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)

    @classmethod
    def _saved_answer_citation_payload(cls, citation: WorkbenchCitation) -> dict[str, object]:
        """Bind the complete source text without repeating it in every claim."""
        payload = cls._workflow_citation_payload(citation)
        # Existing saved-work validation compares this full-unit digest with
        # current exact text. Repeated full excerpts could exceed the bounded
        # conversation payload; omitting them does not shorten the text basis.
        del payload["excerpt"]
        return payload

    def _noted_answer_payload(
        self,
        answer: VerifiedAnswer,
        evidence: Mapping[str, WorkbenchCitation],
    ) -> dict[str, object]:
        notice = ""
        schema = ""
        if answer.model_called:
            client = getattr(self.generator, "client", None)
            notice = str(getattr(client, "model_notice", "") or "")
            mode = str(getattr(client, "schema_mode", "") or "")
            schema = {
                "verified": "verified",
                "validate_and_retry": "not enforced / validated locally",
                "refused": "refused",
            }.get(mode, "")
        payload = self._answer_payload(answer, evidence)
        if notice:
            payload["model_notice"] = notice
        if schema:
            payload["schema_enforcement"] = schema
        return payload

    @classmethod
    def _answer_payload(
        cls, answer: VerifiedAnswer,
        evidence: Mapping[str, WorkbenchCitation],
    ) -> dict[str, object]:
        # This is persisted work, so display-only staff payloads are insufficient:
        # transcript moment links intentionally survive text corrections.
        def claim_payload(claim) -> dict[str, object]:
            return {
                "text": claim.text,
                "citations": [
                    cls._saved_answer_citation_payload(evidence[identifier])
                    for identifier in claim.evidence_ids
                    if identifier in evidence
                ],
            }
        # Keep the legacy combined limitation for conversation display, while
        # retaining provenance for saved-work consumers and later compilation.
        source_limitation = answer.source_limitation if answer.verification_notice else answer.limitation
        payload: dict[str, object] = {
            "kind": (
                "generated"
                if answer.model_called and answer.answerable
                else "not-supported"
            ),
            "answerable": answer.answerable,
            **({"generator_answerable": False} if answer.generator_answerable is False else {}),
            "introduction": answer.introduction,
            "claims": [claim_payload(claim) for claim in answer.claims],
            "limitation": claim_payload(answer.limitation) if answer.limitation else None,
            "source_limitation": claim_payload(source_limitation) if source_limitation else None,
            "verification_notice": answer.verification_notice,
            "missing_information": answer.missing_information,
            "model_called": answer.model_called,
            "elapsed_ms": answer.elapsed_ms,
            "omitted_claims": answer.omitted_claims,
        }
        if answer.evidence_notice:
            payload["evidence_notice"] = answer.evidence_notice
        if not answer.answerable and evidence:
            payload["source_matches"] = [
                cls._saved_answer_citation_payload(citation)
                for citation in evidence.values()
            ]
        return payload

    @staticmethod
    def _verification_abstention() -> VerifiedAnswer:
        return VerifiedAnswer(
            False,
            "The retrieved passages require direct review.",
            (),
            None,
            REJECTED_ANSWER_NOTICE,
            (),
            True,
            0,
        )

    def ask(
        self,
        matter: MatterRecord,
        conversation: ConversationRecord,
        question: str,
    ) -> MessageRecord:
        value = " ".join((question or "").split()).strip()
        if not value or len(value) > MAX_QUESTION_CHARS:
            raise WorkspaceProblem("Question must be between 1 and 2,000 characters.")
        prior = self.workspace.messages(matter.matter_id, conversation.conversation_id)
        self.workspace.append_message(
            matter.matter_id, conversation.conversation_id, "user", value
        )
        retrieval_query = self._retrieval_question(value, prior)
        intent = classify_question(value)
        retrieval_boundary: dict[str, str] = {}
        citations = self._answer_evidence_citations(
            matter,
            self._answer_search(matter, value, retrieval_query, retrieval_boundary=retrieval_boundary),
            required_kinds=intent.required_evidence_kinds,
        )
        evidence = {
            f"S{index}": citation
            for index, citation in enumerate(citations, 1)
        }
        packet, windows = answer_evidence_packet(value, evidence, context=retrieval_query)
        history = tuple((message.role, message.content) for message in prior[-6:])
        try:
            with generation_matter_scope(self.workspace, matter.matter_id):
                answer = self.generator.answer(value, packet, history=history)
        except GenerationGroundingRejected:
            answer = self._verification_abstention()
        payload = self._noted_answer_payload(answer, evidence)
        with self.source_store(matter).mutation_guard():
            if any(
                self._current_workflow_citation(matter, citation) is None
                for citation in citations
            ):
                raise WorkspaceProblem(
                    "A source changed while this answer was being prepared. Ask the question again to use the current source."
                )
            self._assert_current_payload_support(
                matter,
                payload,
                failure=WorkspaceProblem,
                message=(
                    "A source changed while this answer was being prepared. "
                    "Ask the question again to use the current source."
                ),
            )
            with self.workspace._lock:
                readiness, payload["source_coverage"] = self._completion_source_coverage(matter, retrieval_boundary)
                evidence_shape = modality_coverage(value, evidence, answer.used_evidence_ids)
                if evidence_shape:
                    payload["modality_coverage"] = evidence_shape
                payload["review_scope"] = _focused_answer_scope(
                    value,
                    readiness,
                    answer,
                    evidence,
                )
                disclose_evidence_windows(payload, windows)
                return self.workspace.append_message(
                    matter.matter_id,
                    conversation.conversation_id,
                    "assistant",
                    answer.text,
                    payload,
                )

    def queue_answer(
        self, matter, conversation, question, request_key, actor_id,
        source_set_id=None, notebook_mode=None, notebook_item_ids=(), *,
        use_saved_context=False, expected_selection_revision=None,
        check_authority=lambda: None,
    ):
        from .answer_context import freeze
        from .matter_context import MatterContextService
        # Guard order is source then workspace; the callback executes inside the
        # existing atomic job transaction, only for a new request key.
        with self.source_store(matter).mutation_guard():
            service = MatterContextService(self.assertion_service(matter))
            def snapshot():
                scope_ids = (self.workspace.source_set_document_ids(matter.matter_id, source_set_id)
                             if source_set_id else None)
                result = freeze(service, matter.matter_id, actor_id, expected_selection_revision,
                                scope_ids, source_set_id)
                from .answer_context import admit
                admit(result, (), lambda ref: self._context_original(matter, ref),
                      classify_question(question).excluded_evidence_kinds)
                return result
            job, created = self.workspace.queue_answer_job(
                matter.matter_id, conversation.conversation_id if conversation else None,
                actor_id, question, request_key, source_set_id, notebook_mode, notebook_item_ids,
                use_saved_context=use_saved_context, snapshot_builder=snapshot,
                check_authority=check_authority)
        if self.answers is not None:
            self.answers.notify()
        return job, created

    def _context_original(self, matter, reference):
        # Validate the complete reference (including its recorded prefix basis),
        # then admit the full original through ordinary citation controls.
        service = self.entity_service(matter)
        if service.validate_references([reference]) != frozenset({0}):
            return None
        document = self.source_store(matter).get(reference['document_id'])
        ordinal = int(reference['chunk_id'].removeprefix('chunk-'))
        unit = document.parsed_units()[ordinal - 1]
        citation = self._citation(matter, self._candidate(matter, document, unit, ordinal))
        return self._current_workflow_citation(matter, citation)

    def _validate_answer_context(self, matter, job, snapshot, citations=()):
        from .answer_context_repository import AnswerContextRepository
        from .answer_context import references
        if (snapshot['matter_id'] != job.matter_id or snapshot['actor_id'] != job.actor_id or
            snapshot['job_id'] != job.job_id or snapshot['conversation_id'] != job.conversation_id):
            raise WorkspaceProblem('Accepted context does not match this answer request.')
        with self.source_store(matter).mutation_guard(), self.workspace._lock:
            AnswerContextRepository(self.workspace).fence(job)
            if snapshot['source_set_id']:
                ids = self.workspace.source_set_document_ids(matter.matter_id, snapshot['source_set_id'])
                if sorted(ids) != snapshot['source_ids']:
                    raise WorkspaceProblem('The selected source set changed. Submit a new request with a reviewed scope.')
            refs = references(snapshot)
            if self.entity_service(matter).validate_references(refs) != frozenset(range(len(refs))):
                raise WorkspaceProblem('Selected original support changed or became unavailable. Repair the selection and submit again.')
            if any(self._current_workflow_citation(matter, citation) is None for citation in citations):
                raise WorkspaceProblem('An admitted original changed before dispatch or save. Submit a new request.')

    def _process_answer_job(
        self,
        job: AnswerJobRecord,
        report_stage: Callable[[str, str], None],
        cancelled: Callable[[], bool],
    ) -> AnswerResult:
        try:
            try:
                self.workspace.membership(job.matter_id, job.actor_id)
            except KeyError as exc:
                raise AnswerJobFailure(
                    "Access to this matter was removed before the answer began."
                ) from exc
            matter = self._matter_by_id(job.matter_id)
            readiness = self.workspace.matter_readiness(matter.matter_id)
            if not readiness.can_query:
                raise AnswerJobFailure(
                    "Matter preparation changed before this answer began. Wait for "
                    "active processing to finish, or resolve an attention item if no "
                    "source is searchable, then try again."
                )
            conversation = self.workspace.get_conversation(
                matter.matter_id, job.conversation_id
            )
            messages = self.workspace.messages(
                matter.matter_id, conversation.conversation_id
            )
            question_message = next(
                (
                    message
                    for message in messages
                    if message.message_id == job.question_message_id
                    and message.role == "user"
                ),
                None,
            )
            if question_message is None or question_message.content != job.question:
                raise AnswerJobFailure(
                    "The saved question could not be matched to this conversation."
                )
            prior = tuple(
                message
                for message in messages
                if message.ordinal < question_message.ordinal
            )
            from .answer_context_repository import AnswerContextRepository
            from .answer_context import orientation, admit
            from .recorded_generation import RecordedDispatch
            context_repository = AnswerContextRepository(self.workspace)
            with self.workspace._lock:
                selected_snapshot = context_repository.snapshot(job.matter_id, job.job_id)
            if selected_snapshot is not None:
                self._validate_answer_context(matter, job, selected_snapshot)
            retrieval_query = self._retrieval_question(job.question, prior)
            notebook_mode, notebook_items = self.workspace.answer_notebook_context(
                matter.matter_id, job.job_id
            )
            notebook_context = self._notebook_working_context(notebook_items)
            if notebook_context:
                retrieval_query = append_notebook_query(retrieval_query, notebook_items)
            source_set_id = self.workspace.answer_source_set_id(
                matter.matter_id, job.job_id
            )
            scoped_document_ids, retrieval_boundary = self._answer_source_boundary(matter, source_set_id)
            if scoped_document_ids is not None and not scoped_document_ids:
                raise AnswerJobFailure(
                    "The selected source set is empty. Add sources to it or use all searchable sources."
                )
            from .workbench_assistant import case_assistant_enabled, run_workbench_assistant_job
            if selected_snapshot is None and case_assistant_enabled(getattr(self.generator, "client", None)):
                return run_workbench_assistant_job(
                    self, job, matter, prior=prior, scoped_document_ids=scoped_document_ids,
                    retrieval_boundary=retrieval_boundary, notebook_items=notebook_items,
                    report_stage=report_stage, cancelled=cancelled,
                )

            def retrieval_stage(stage_key: str) -> None:
                report_stage(stage_key, ANSWER_STAGE_MESSAGES[stage_key])

            intent = classify_question(job.question)
            citations = self._answer_evidence_citations(
                matter,
                self._answer_search(
                    matter,
                    job.question,
                    retrieval_query,
                    stage_callback=retrieval_stage,
                    document_ids=scoped_document_ids,
                    retrieval_boundary=retrieval_boundary,
                ),
                required_kinds=intent.required_evidence_kinds,
            )
            recorded_dispatch = None
            if selected_snapshot is not None:
                with self.source_store(matter).mutation_guard(), self.workspace._lock:
                    self._validate_answer_context(matter, job, selected_snapshot)
                    citations, routes, omissions = admit(selected_snapshot, citations,
                        lambda ref: self._context_original(matter, ref), intent.excluded_evidence_kinds)
                notebook_context = orientation(selected_snapshot, citations)
                recorded_dispatch = RecordedDispatch(context_repository, job,
                    lambda: self._validate_answer_context(matter, job, selected_snapshot, citations),
                    dict(evidence=[dict(self._workflow_citation_payload(c), **route)
                                   for c, route in zip(citations, routes, strict=True)], omissions=omissions,
                         selected_records='all; whole required support groups',
                         retrieval='existing bounded focused retrieval; not exhaustive',
                         history='existing last-six-message bounded history; independent of saved selection'))
            if cancelled():
                raise AnswerJobFailure("Answer cancelled.")
            evidence = {
                f"S{index}": citation
                for index, citation in enumerate(citations, 1)
            }
            packet, windows = answer_evidence_packet(job.question, evidence, context=retrieval_query)
            history = tuple(
                (message.role, message.content) for message in prior[-6:]
            )

            def generation_stage(stage_key: str) -> None:
                persisted_stage = "generating" if stage_key == "repairing" else stage_key
                report_stage(persisted_stage, ANSWER_STAGE_MESSAGES[stage_key])

            try:
                with generation_matter_scope(self.workspace, job.matter_id):
                    answer = self.generator.answer(
                        job.question,
                        packet,
                        history=history,
                        working_context=notebook_context,
                        stage_callback=generation_stage,
                        **({"recorded_dispatch": recorded_dispatch} if recorded_dispatch is not None else {}),
                    )
            except GenerationGroundingRejected:
                answer = self._verification_abstention()
            try:
                self.workspace.membership(job.matter_id, job.actor_id)
            except KeyError as exc:
                raise AnswerJobFailure(
                    "Access to this matter was removed before the answer completed."
                ) from exc
            payload = self._noted_answer_payload(answer, evidence)
            if selected_snapshot is not None:
                payload['recorded_context_job'] = job.job_id
                payload['recorded_context_attempt'] = job.attempts
            evidence_shape = modality_coverage(
                job.question,
                evidence,
                answer.used_evidence_ids,
            )
            if evidence_shape:
                payload["modality_coverage"] = evidence_shape
            readiness, payload["source_coverage"] = self._completion_source_coverage(matter, retrieval_boundary)
            payload["review_scope"] = _focused_answer_scope(
                job.question,
                readiness,
                answer,
                evidence,
            )
            disclose_evidence_windows(payload, windows)
            if source_set_id is not None:
                payload["source_scope"] = self.workspace.source_set(
                    matter.matter_id, source_set_id
                ).name
            if notebook_items:
                payload["notebook_context"] = {
                    "mode": notebook_mode,
                    "count": len(notebook_items),
                    "items": [
                        {
                            "item_id": item.notebook_item_id,
                            "item_type": item.item_type,
                            "status": item.status,
                            "title": item.title,
                        }
                        for item in notebook_items
                    ],
                }
            from .workbench_search import attach_leads_and_compact, safe_evidence_search_payload

            lead_rows, search_cov, search_subq, _ = safe_evidence_search_payload(
                self, matter, job.question, document_ids=scoped_document_ids, conversation_id=job.conversation_id,
            )
            safe_content, compacted_payload = attach_leads_and_compact(
                self, payload, answer.text, supported=bool(answer.answerable),
                search_leads=lead_rows, search_coverage=search_cov, search_subqueries=search_subq,
            )
            return AnswerResult(safe_content, compacted_payload, tuple(citations),
                retrieval_source_fingerprint=retrieval_boundary.get("source_fingerprint", ""),
                verified_answer=answer)
        except AnswerJobFailure:
            raise
        except WorkspaceProblem as exc:
            raise AnswerJobFailure(str(exc)) from exc
        except RetrievalUnavailable as exc:
            raise AnswerJobFailure(
                "Search could not run. Your sources are still saved; try again in a moment."
            ) from exc
        except GenerationApprovalRequired as exc:
            raise AnswerJobFailure(str(exc)) from exc
        except GenerationUnavailable as exc:
            base = "Answering is temporarily unavailable. Search and source review still work."
            diag = getattr(exc, "diagnostic", None)
            detail = diag.summary() if diag is not None else ""
            raise AnswerJobFailure(f"{base} ({detail})" if detail else base) from exc
        except GenerationRejected as exc:
            raise AnswerJobFailure(
                "No generated answer was retained after automated checks. Try a narrower question or search the matter."
            ) from exc

    def _assert_current_payload_support(
        self,
        matter: MatterRecord,
        value: object,
        *,
        failure: type[Exception],
        message: str,
    ) -> None:
        """Resolve every nested support token while source mutation is locked."""

        stack = [value]
        seen: set[str] = set()
        try:
            while stack:
                item = stack.pop()
                if isinstance(item, Mapping):
                    token_value = item.get("support_token")
                    if token_value is not None:
                        token = str(token_value)
                        if token not in seen:
                            support = self.support(matter, token)
                            seen.add(token)
                            if item.get("source_name") not in {
                                None,
                                support.source_name,
                            } or item.get("location") not in {
                                None,
                                support.location,
                            }:
                                raise KeyError(token)
                    stack.extend(item.values())
                elif isinstance(item, (list, tuple)):
                    stack.extend(item)
        except (KeyError, TypeError, ValueError) as exc:
            raise failure(message) from exc

    def _finish_answer_job(
        self, job: AnswerJobRecord, result: AnswerResult
    ) -> MessageRecord | None:
        matter = self._matter_by_id(job.matter_id)
        with self.source_store(matter).mutation_guard():
            if (result.payload.get("case_assistant") or {}).get("proof_bundle"):
                from .workbench_proof import replay_saved_proof
                try:
                    replay_saved_proof(self, matter, job.actor_id, result.payload)
                except (ValueError, KeyError, TypeError, OSError, IndexError) as exc:
                    raise AnswerJobFailure("Evidence changed before the answer was saved.") from exc
            if result.payload.get('recorded_context_job'):
                from .answer_context_repository import AnswerContextRepository
                with self.workspace._lock:
                    snapshot = AnswerContextRepository(self.workspace).snapshot(job.matter_id, job.job_id)
                    if snapshot is None:
                        raise AnswerJobFailure('The accepted context snapshot is unavailable.')
                    self._validate_answer_context(matter, job, snapshot, result.citations)
            if any(
                not isinstance(citation, WorkbenchCitation)
                or self._current_workflow_citation(matter, citation) is None
                for citation in result.citations
            ):
                raise AnswerJobFailure(
                    "A source changed while this answer was being prepared. Try again to use the current source."
                )
            self._assert_current_payload_support(
                matter,
                result.payload,
                failure=AnswerJobFailure,
                message=(
                    "A source changed while this answer was being prepared. "
                    "Try again to use the current source."
                ),
            )
            with self.workspace._lock:
                payload = dict(result.payload)
                if result.retrieval_source_fingerprint is not None:
                    readiness, payload["source_coverage"] = self._completion_source_coverage(matter,
                        {"source_fingerprint": result.retrieval_source_fingerprint,
                         "source_set_id": self.workspace.answer_source_set_id(matter.matter_id, job.job_id) or ""})
                    if result.verified_answer is not None:
                        payload["review_scope"] = _focused_answer_scope(job.question, readiness,
                            result.verified_answer,
                            {f"S{index}": citation for index, citation in enumerate(result.citations, 1)})
                        if "evidence_windows" in payload:
                            disclose_evidence_windows(payload, payload["evidence_windows"])
                return self.workspace.finish_answer_job(
                    job.job_id,
                    content=result.content,
                    payload=payload,
                )

    def record_answer_error(
        self,
        matter: MatterRecord,
        conversation: ConversationRecord,
        message: str,
    ) -> MessageRecord:
        return self.workspace.append_message(
            matter.matter_id,
            conversation.conversation_id,
            "assistant",
            message,
            {"kind": "error"},
        )

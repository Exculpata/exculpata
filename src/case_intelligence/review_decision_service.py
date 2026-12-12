"""Classify one frozen source while preserving the identity of each inspected passage."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Protocol

from .generation_errors import GenerationRejected
from .store_records import ReviewDecisionRecord
from .workflow_jobs import ReviewDecisionResult, WorkflowFailure


class Passage(Protocol):
    document_id: str
    source_version_id: str


class Classification(Protocol):
    decision: str
    rationale: str
    used_evidence_ids: tuple[str, ...]


def source_is_current(
    decision: ReviewDecisionRecord, *, read_document: Callable, content_basis: Callable | None,
) -> bool:
    try:
        document = read_document(decision.document_id)
    except KeyError:
        return False
    return bool(
        document.state == "ready"
        and document.version_id == decision.source_version_id
        and decision.source_basis_digest
        and (content_basis is None or content_basis(document) == decision.source_basis_digest)
    )


def changed_source(*, before_search: bool = False) -> ReviewDecisionResult:
    return ReviewDecisionResult(
        "needs_attention",
        "This source changed after the source list was frozen, so its replacement was not reviewed."
        if before_search else
        "This source changed while it was being checked, so no decision was saved from the replacement.",
        (),
        "Run a new source check to evaluate the current source version.",
    )


def review_passages(
    decision: ReviewDecisionRecord,
    *,
    authorize: Callable[[], None],
    cancelled: Callable[[], bool],
    current: Callable[[], bool],
    retrieve: Callable[[], Sequence[Passage]],
    resolve: Callable[[Passage], Passage | None],
    classify: Callable[[Mapping[str, Passage]], Classification],
    serialize: Callable[[Passage], Mapping[str, object]],
) -> ReviewDecisionResult:
    """Authorize each model submission and recheck the frozen evidence after it returns."""
    def validated(passages: Sequence[Passage]) -> dict[str, Passage] | None:
        result = {}
        for ordinal, item in enumerate(passages, start=1):
            try:
                citation = resolve(item)
            except KeyError:
                return None
            if (
                citation is None
                or citation.document_id != decision.document_id
                or citation.source_version_id != decision.source_version_id
            ):
                return None
            result[f"S{ordinal}"] = citation
        return result if current() else None

    if not current():
        return changed_source(before_search=True)
    passages = validated(retrieve())
    if passages is None:
        return changed_source()
    if not passages:
        return ReviewDecisionResult(
            "needs_attention",
            "No matching passage was found by this search, so the source was not "
            "classified as included or excluded.",
            (),
            "Review this source directly or refine the saved criterion, then run a new source check.",
        )

    if cancelled():
        raise WorkflowFailure("Review cancelled.")
    authorize()
    try:
        classification = classify(passages)
    except GenerationRejected:
        classification = None
    if cancelled():
        raise WorkflowFailure("Review cancelled.")
    authorize()
    checked = validated(tuple(passages.values()))
    if checked is None:
        return changed_source()
    if classification is None or classification.decision not in {"include", "not_identified"} or (
        classification.decision == "include"
        and (
            not classification.used_evidence_ids
            or not set(classification.used_evidence_ids).issubset(checked)
        )
    ):
        return ReviewDecisionResult(
            "needs_attention",
            "Potentially relevant passages were found, but no inclusion decision was retained after automated checks.",
            [serialize(item) for item in checked.values()],
            "Automated checks did not retain an inclusion decision. Review the source directly.",
        )
    if classification.decision == "include":
        return ReviewDecisionResult(
            "included",
            classification.rationale[:4_000],
            [serialize(checked[identifier]) for identifier in classification.used_evidence_ids],
        )
    return ReviewDecisionResult(
        "excluded",
        classification.rationale,
        [serialize(item) for item in tuple(checked.values())[:4]],
    )

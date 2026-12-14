"""Draft interview or discovery questions from verified passages.

Questions are not factual claims, so they get their own bounded check
(assistant actions brief, decision 3): each question cites 1-4 of the supplied
passages, shares wording with them, and any quoted text or number in it appears
in a cited passage. Questions that fail are dropped with an omission notice.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Mapping, Sequence

from .evidence_contracts import (
    MAX_EVIDENCE_CHARS, MAX_EVIDENCE_ITEM_CHARS,
    MAX_EVIDENCE_ITEMS, EvidenceItem,
)
from .generation_errors import GenerationGroundingRejected, GenerationRejected, GenerationUnavailable
from .question_validation import (
    TARGET_QUESTIONS as TARGET_QUESTIONS, MAX_DRAFTED_QUESTIONS,
    MAX_DRAFTED_QUESTION_CHARS as MAX_DRAFTED_QUESTION_CHARS, MAX_TOPIC_CHARS,
    QUESTION_OMISSION_NOTICE as QUESTION_OMISSION_NOTICE, PURPOSES, _digit_tokens as _digit_tokens,
    QUESTION_SCHEMA as QUESTION_SCHEMA, DraftedQuestion, VerifiedQuestionDraft,
    question_prompt as question_prompt, _normalized as _normalized, quoted_spans as quoted_spans,
    unmatched_quote as unmatched_quote, unsupported_quotes as unsupported_quotes,
    verify_question as verify_question, inspect_question as inspect_question,
    question_key as question_key, _near_duplicate as _near_duplicate,
)


def verify_question_draft(raw: Mapping[str, object], evidence: Sequence[EvidenceItem]
                          ) -> tuple[tuple[DraftedQuestion, ...], int]:
    from .question_grounding import QuestionDraftReceipt, audit_attempts
    if isinstance(raw, QuestionDraftReceipt):
        reviewed = raw.review(evidence)
        return reviewed.questions, reviewed.omitted
    if not isinstance(raw, Mapping) or set(raw) != {"questions"} or not isinstance(raw.get("questions"), list):
        raise GenerationRejected("The drafted questions did not match the required structure.")
    values = raw["questions"]
    if len(values) > MAX_DRAFTED_QUESTIONS:
        raise GenerationRejected("The drafted questions did not match the required structure.")
    reviewed = audit_attempts((raw,), evidence)
    return reviewed.questions, reviewed.omitted


def passage_basis(evidence: Sequence[EvidenceItem]) -> str:
    """A digest of exactly the passages a draft was made from, to bind its save to them.

    A corrected transcript can keep its passage identity while its text changes, so
    the basis covers each passage's label, location, kind and text.
    """
    rows = [[item.evidence_id, item.source_name, item.location, item.evidence_kind, item.excerpt]
            for item in evidence]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def validate_evidence(evidence: Sequence[EvidenceItem]) -> tuple[EvidenceItem, ...]:
    bounded = tuple(evidence)
    if not bounded or len(bounded) > MAX_EVIDENCE_ITEMS:
        raise ValueError("Question drafting needs one to twelve passages.")
    identifiers: set[str] = set()
    total = 0
    for item in bounded:
        if (not re.fullmatch(r"S(?:[1-9]|1[0-2])", item.evidence_id) or item.evidence_id in identifiers
                or not item.source_name or not item.location or not isinstance(item.excerpt, str)
                or len(item.excerpt) > MAX_EVIDENCE_ITEM_CHARS):
            raise ValueError("Question drafting evidence is incomplete.")
        identifiers.add(item.evidence_id)
        total += len(item.excerpt)
    if total > MAX_EVIDENCE_CHARS:
        raise ValueError("Question drafting evidence is too large.")
    return bounded


def draft_questions(service, purpose: str, topic: str, evidence: Sequence[EvidenceItem]) -> VerifiedQuestionDraft:
    """Ask the configured generator for questions, then keep only those that pass the check."""
    if purpose not in PURPOSES:
        raise ValueError("Unknown question purpose.")
    bounded = validate_evidence(evidence)
    from .question_output_policy import has_usable_content, question_outcome
    if not has_usable_content(bounded):
        return VerifiedQuestionDraft(purpose, (), 0, 0, question_outcome(None, bounded))
    topic = " ".join((topic or "").split())[:MAX_TOPIC_CHARS]
    draft = getattr(service.client, "draft_questions", None)
    if not callable(draft) or not service.available:
        raise GenerationUnavailable("Drafting is temporarily unavailable. Search and source review still work.")
    started = time.monotonic()
    if not service._admission.acquire(timeout=30):
        raise GenerationUnavailable("The answer queue is full. Try again in a moment.")
    try:
        with service._counter_lock:
            service.requests_started += 1
        raw = draft(purpose=purpose, topic=topic, evidence=bounded)
        with service._counter_lock:
            service.requests_completed += 1
    finally:
        service._admission.release()
    outcome = question_outcome(raw, bounded)
    try:
        questions, omitted = verify_question_draft(raw, bounded)
    except GenerationRejected as exc:
        raise GenerationRejected(outcome["notice"]) from exc
    if not questions:
        if not outcome["generation_complete"]:
            raise GenerationUnavailable(outcome["notice"])
        raise GenerationGroundingRejected(outcome["notice"])
    return VerifiedQuestionDraft(purpose, questions, omitted, round((time.monotonic() - started) * 1_000), outcome)

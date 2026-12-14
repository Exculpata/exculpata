"""Shared evidence packet limits, immutable claims and original-source verification."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Mapping
from .review_budget import DEFAULT_REVIEW_BUDGET


MAX_QUESTION_CHARS = 2_000
MAX_EVIDENCE_ITEMS = DEFAULT_REVIEW_BUDGET.synthesis_inputs
MAX_EVIDENCE_CHARS = DEFAULT_REVIEW_BUDGET.evidence_chars
MAX_EVIDENCE_ITEM_CHARS = DEFAULT_REVIEW_BUDGET.evidence_item_chars
MAX_ANSWER_CLAIMS = 8
# Retain the exact historical value for saved-work readers. New service output
# describes the checks performed without claiming semantic verification.
LEGACY_VERIFICATION_OMISSION_NOTICE = "Some generated statements were omitted because their source support could not be verified."
VERIFICATION_OMISSION_NOTICE = "Some generated statements were omitted because they did not pass citation and text checks."
MAX_HISTORY_CHARS = 6_000
MAX_WORKING_CONTEXT_CHARS = 12_000
MAX_RESPONSE_BYTES = 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 90.0
_TOKEN = re.compile(r"[a-z0-9]+")
_NUMBER = re.compile(r"\b\d[\d:./-]*\b")
_QUOTE = re.compile(r"[\"“]([^\"”]{4,240})[\"”]")
_SINGLE_QUOTE = re.compile(r"['‘]([^'’]{4,240})['’]")
_EVIDENCE_MARKER = re.compile(r"\[(?:S|E)\d+\]", re.IGNORECASE)
_TRANSCRIPT_ATTRIBUTION = re.compile(
    r"^(?:according to the machine transcript,?\s*|"
    r"the machine transcript appears to (?:say|state|indicate|describe|mention|reflect)"
    r"(?: that)?\s*)",
    re.IGNORECASE,
)
_TRANSCRIPT_ATTRIBUTION_REFERENCE = re.compile(
    r"(?:according\s+to\s+(?:the\s+)?(?:machine\s+)?transcript,?\s*|"
    r"(?:(?:the|a)\s+)?(?:(?:machine|audio)[-\s]+)?transcript"
    r"(?:\s+evidence)?\s+"
    r"(?:appears\s+to\s+)?(?:say|says|said|state|states|stated|indicate|"
    r"indicates|indicated|describe|describes|described|mention|mentions|"
    r"mentioned|reflect|reflects|reflected)(?:\s+that)?\s*)",
    re.IGNORECASE,
)
_NEGATION_WORDS = {"cannot", "neither", "never", "no", "none", "nor", "not", "without"}
_STOP_WORDS = {
    "a", "about", "after", "again", "all", "also", "an", "and", "are", "as",
    "at", "be", "because", "before", "between", "both", "but", "by", "did",
    "do", "does", "during", "each", "for", "from", "had", "has", "have", "he",
    "her", "his", "i", "in", "into", "is", "it", "its", "not", "of", "on", "or",
    "our", "she", "so", "that", "the", "their", "then", "there", "these", "they",
    "this", "to", "was", "were", "what", "when", "where", "which", "while", "who",
    "with", "would",
}
TRANSCRIPT_EVIDENCE_KIND = "transcript"
MEDIA_TRANSCRIPT_NOTICE = (
    "Transcript-based orientation: this answer reports what the machine transcript "
    "appears to say. It does not establish that an event occurred or that a speaker "
    "was identified correctly. Transcription, translation, and diarization can be "
    "mistaken; review the recording at the cited timestamps."
)


@dataclass(frozen=True)
class EvidenceItem:
    evidence_id: str
    source_name: str
    location: str
    excerpt: str
    evidence_kind: str = "document"
    document_id: str = ""


@dataclass(frozen=True)
class VerifiedClaim:
    text: str
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class VerifiedAnswer:
    answerable: bool
    introduction: str
    claims: tuple[VerifiedClaim, ...]
    limitation: VerifiedClaim | None
    missing_information: str
    used_evidence_ids: tuple[str, ...]
    model_called: bool
    elapsed_ms: int
    omitted_claims: int = 0
    evidence_notice: str = ""
    # Retain consumed output slots even when identical verified claims collapse.
    # Classification callers must not infer completeness from the shorter list.
    duplicate_claims: int = 0
    # Legacy limitation/text retain the combined display used by conversations.
    # When verification_notice is present, source_limitation is the separate
    # sourced qualification (possibly None); the notice has no source support.
    source_limitation: VerifiedClaim | None = None
    verification_notice: str = ""
    # Explicit raw-model abstention, distinct from no evidence or rejected claims.
    generator_answerable: bool | None = None

    @property
    def text(self) -> str:
        if not self.answerable:
            return self.missing_information or self.introduction
        parts = [self.introduction, *(claim.text for claim in self.claims)]
        if self.limitation is not None:
            parts.append(f"Limitation: {self.limitation.text}")
        return "\n".join(part for part in parts if part)


@dataclass(frozen=True)
class VerifiedReviewDecision:
    decision: str
    rationale: str
    used_evidence_ids: tuple[str, ...]
    model_called: bool
    elapsed_ms: int


def _tokens(value: str) -> tuple[str, ...]:
    return tuple(_TOKEN.findall(value.casefold()))


def _verify_text(text: object, evidence_ids: object, evidence: Mapping[str, EvidenceItem]) -> VerifiedClaim | None:
    if not isinstance(text, str):
        return None
    normalized = " ".join(text.split()).strip()
    if not normalized or len(normalized) > 800 or _EVIDENCE_MARKER.search(normalized):
        return None
    if not isinstance(evidence_ids, list) or not 1 <= len(evidence_ids) <= 4:
        return None
    identifiers: list[str] = []
    for identifier in evidence_ids:
        if not isinstance(identifier, str) or identifier not in evidence or identifier in identifiers:
            return None
        identifiers.append(identifier)
    cited = tuple(evidence[identifier] for identifier in identifiers)
    cited_kinds = {item.evidence_kind for item in cited}
    # A single generated sentence cannot safely attribute individual clauses to
    # different evidence kinds: aggregate token overlap could otherwise let a
    # document and transcript support each other's swapped attribution.  The
    # prompt requires one independently supported claim per kind, so fail this
    # claim closed and allow the ordinary repair pass to split it.
    if len(cited_kinds) != 1:
        return None
    transcript_only = cited_kinds == {TRANSCRIPT_EVIDENCE_KIND}
    attribution = _TRANSCRIPT_ATTRIBUTION.match(normalized)
    if (
        _TRANSCRIPT_ATTRIBUTION_REFERENCE.search(normalized) is not None
        and not transcript_only
    ):
        return None
    coverage_text = normalized
    if transcript_only:
        if attribution is None:
            return None
        coverage_text = normalized[attribution.end():].lstrip(" ,:;-–—")
        if not coverage_text:
            return None
    source_text = "\n".join(item.excerpt for item in cited).casefold()
    for quoted in _QUOTE.findall(normalized):
        if " ".join(quoted.casefold().split()) not in " ".join(source_text.split()):
            return None
    source_numbers = set(_NUMBER.findall(source_text))
    if any(number not in source_numbers for number in _NUMBER.findall(normalized.casefold())):
        return None
    claim_tokens = _tokens(coverage_text)
    claim_terms = [
        token for token in claim_tokens if token not in _STOP_WORDS and len(token) > 2
    ]
    source_terms = set(_tokens(source_text))
    if claim_terms:
        overlap = sum(1 for token in claim_terms if token in source_terms)
        coverage_ratio = 0.45 if transcript_only else 0.60
        required = min(
            len(claim_terms),
            max(
                2 if len(claim_terms) >= 2 else 1,
                math.ceil(len(claim_terms) * coverage_ratio),
            ),
        )
        if overlap < required:
            return None
        claim_negated = bool(_NEGATION_WORDS.intersection(claim_tokens))
        best_sentence_tokens: tuple[str, ...] = ()
        best_overlap = -1
        for sentence in re.split(r"[\n.!?;]+", source_text):
            sentence_tokens = _tokens(sentence)
            sentence_terms = set(sentence_tokens)
            sentence_overlap = sum(1 for token in claim_terms if token in sentence_terms)
            if sentence_overlap > best_overlap:
                best_sentence_tokens = sentence_tokens
                best_overlap = sentence_overlap
        if (
            best_overlap >= math.ceil(len(claim_terms) * coverage_ratio)
            and bool(_NEGATION_WORDS.intersection(best_sentence_tokens)) != claim_negated
        ):
            return None
    return VerifiedClaim(normalized, tuple(identifiers))


def _exact_original_span(claim, evidence_map):
    """Additional C guard: context cannot supply a missing noun or attribution."""
    if claim is None:
        return None
    span = claim.text
    if all(evidence_map[i].evidence_kind == TRANSCRIPT_EVIDENCE_KIND for i in claim.evidence_ids):
        attribution = _TRANSCRIPT_ATTRIBUTION.match(span)
        if attribution:
            span = span[attribution.end():].lstrip(" ,:;-–—")
    span = " ".join(span.casefold().split()).strip(' .')
    return claim if span and all(span in " ".join(evidence_map[i].excerpt.casefold().split())
                                for i in claim.evidence_ids) else None


def verify_original_claim(text, support_ids, originals):
    """Revalidate a saved claim against originals, never intermediate prose."""
    return _verify_text(text, support_ids, originals)


UNVALIDATED_MODEL_LABEL = "unvalidated model"


def unattested_model_notice(model_id: str) -> str:
    """A configured identifier without a revision cannot inherit a harness pass."""
    return UNVALIDATED_MODEL_LABEL if model_id.strip() else ""


def saved_evidence_window(payload, citation):
    """Select a new answer's window without guessing a legacy answer's basis."""
    from .store_records import WorkspaceProblem
    if "evidence_windows" not in payload:
        return None
    windows = payload["evidence_windows"]
    if (not isinstance(windows, dict) or windows.get("version") != 1
            or not isinstance(windows.get("passages"), list)
            or len(windows["passages"]) > MAX_EVIDENCE_ITEMS):
        raise WorkspaceProblem("Saved source window is unavailable.")
    matches = [row for row in windows["passages"] if isinstance(row, dict)
               and row.get("support_token") == citation.get("support_token")
               and row.get("excerpt_digest") == citation.get("excerpt_digest")]
    if len(matches) != 1:
        raise WorkspaceProblem("Saved source window is unavailable.")
    return matches[0]


def validated_window_text(text, window):
    """Only called after the ordinary full-unit saved-citation checks succeed."""
    from .store_records import WorkspaceProblem
    fields = ("start", "end", "original_chars", "omitted_chars")
    if not isinstance(window, dict) or any(type(window.get(key)) is not int for key in fields):
        raise WorkspaceProblem("Saved source window is unavailable.")
    start, end = window["start"], window["end"]
    if (not 0 <= start < end <= len(text) or end - start > MAX_EVIDENCE_ITEM_CHARS
            or window["original_chars"] != len(text)
            or window["omitted_chars"] != len(text) - (end - start)):
        raise WorkspaceProblem("Saved source window is unavailable.")
    return text[start:end]


def format_timestamp(milliseconds: int, *, include_millis: bool = False) -> str:
    value = max(int(milliseconds), 0)
    hours, remainder = divmod(value, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1_000)
    if include_millis:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"

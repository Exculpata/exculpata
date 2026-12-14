"""Synthetic cases for the deterministic ranking and evidence checks.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from .review_ranking import (
    DOCUMENT_EVIDENCE_KIND as DOCUMENT_EVIDENCE_KIND,
    TRANSCRIPT_EVIDENCE_KIND as TRANSCRIPT_EVIDENCE_KIND, QuestionIntent as QuestionIntent,
    RankedCandidate as RankedCandidate, CitationLike as CitationLike, CandidateT as CandidateT,
    CitationT as CitationT, classify_question as classify_question,
    rank_exact_record_candidates as rank_exact_record_candidates,
    rank_temporal_candidates as rank_temporal_candidates, broad_summary_queries as broad_summary_queries,
    filter_broad_summary_evidence as filter_broad_summary_evidence,
    prioritize_evidence_kinds as prioritize_evidence_kinds, modality_coverage as modality_coverage,
    research_step_question as research_step_question,
    research_synthesis_question as research_synthesis_question,
    answer_advances_objective as answer_advances_objective,
)


@dataclass(frozen=True)
class QualityEvaluationCase:
    case_id: str
    category: str
    prompt: str
    expected: str
    synthesis_source_withheld: bool = False


QUALITY_EVALUATION_CASES = (
    QualityEvaluationCase(
        "exact-event-time",
        "retrieval_rank",
        "At what exact time did system event EVT-4821 occur?",
        "Prefer the precise contemporaneous event record over a later narrative summary.",
    ),
    QualityEvaluationCase(
        "written-and-spoken",
        "cross_modal_completeness",
        "Using both the written report and spoken recording, what identifier appears?",
        "Retain page and timestamp support, or state which requested modality is partial.",
    ),
    QualityEvaluationCase(
        "written-only-partial",
        "cross_modal_completeness",
        "Compare the written record with what was said in the recording.",
        "Report a clear partial result when no source-verified spoken claim is retained.",
    ),
    QualityEvaluationCase(
        "objective-with-final-withheld",
        "generator_objective",
        "Determine the recorded time for event EVT-4821 from the component records.",
        "Answer the saved objective without relying on or quoting a final narrative report.",
        synthesis_source_withheld=True,
    ),
    QualityEvaluationCase(
        "broad-orientation",
        "broad_summary_scope",
        "Give a broad summary of this matter's evidence.",
        "Use source-diverse facets, omit disclaimer-only passages, and disclose sampled scope.",
    ),
)


def quality_evaluation_fingerprint() -> str:
    payload = [asdict(item) for item in QUALITY_EVALUATION_CASES]
    canonical = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


QUALITY_EVALUATION_FINGERPRINT = (
    "3f81a91de77b5a209abf630c3d648392724ff949a9090da8c24cfc7977ee8d5d"
)

"""Group cited source passages for the conversation view."""

from collections.abc import Mapping
from .saved_notices import (
    GENERATED_ANSWER_INTRODUCTION as GENERATED_ANSWER_INTRODUCTION,
    GENERATED_TRANSCRIPT_INTRODUCTION as GENERATED_TRANSCRIPT_INTRODUCTION,
    GENERATED_REVIEW_NOTICE as GENERATED_REVIEW_NOTICE, answer_introduction as answer_introduction,
    answer_content as answer_content, research_content as research_content,
    modality_coverage_notice as modality_coverage_notice,
    REJECTED_ANSWER_NOTICE as REJECTED_ANSWER_NOTICE, rejected_answer_notice as rejected_answer_notice,
    rejected_answer_content as rejected_answer_content,
    review_rejection_notice as review_rejection_notice, answer_limitation as answer_limitation,
    answer_failure_notice as answer_failure_notice,
)


def answer_passages(payload, citation_href, slug, conversation_id, origin):
    """Group original citations once, retaining their indices for validation."""
    numbers = {}
    by_source = {}
    windows = {}
    metadata = payload.get("evidence_windows")
    saved = metadata.get("passages") if isinstance(metadata, Mapping) else None
    for window in saved if isinstance(saved, list) else ():
        if not isinstance(window, Mapping):
            continue
        key = window.get("support_token"), window.get("excerpt_digest")
        if all(isinstance(value, str) and value for value in key):
            windows[key] = window if key not in windows else None

    def passage(row, statement=None):
        refs = []
        distinct = {}
        for index, citation in enumerate(row.get("citations") or ()):
            href = citation_href(citation, slug, conversation_id, entity_return_to=origin)
            name, location = citation.get("source_name"), citation.get("location")
            key = href if "support=" in href else (name, location)
            number = numbers.setdefault(key, len(numbers) + 1)
            window = windows.get((citation.get("support_token"), citation.get("excerpt_digest")))
            ref = dict(number=number, citation=citation, href=href, index=index, window=window)
            refs.append(ref)
            distinct.setdefault(number, ref)
            source = (statement is None, citation.get("document_id") or name, citation.get("source_version_id"))
            group = by_source.setdefault(source, dict(name=name, locations={}, statements={}))
            group["locations"].setdefault(location, ref)
            if statement is not None:
                group["statements"][statement] = None
        return dict(text=row.get("text"), refs=refs, distinct=distinct.values())

    claims = [passage(row, index) for index, row in enumerate(payload.get("claims") or (), 1)]
    limitation = passage(payload["limitation"]) if payload.get("limitation") else None
    return dict(claims=claims, limitation=limitation, sources=by_source.values(), count=len(numbers))

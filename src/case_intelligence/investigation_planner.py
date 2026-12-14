"""Source-close search proposals. This planner has no tools or scope authority."""
from __future__ import annotations

import re
from typing import Sequence
from .search_proposals import query_key, initial_query as initial_query, validate_proposal


PLANNER_VERSION = 1
MAX_QUEUE = 40
# Prefer identifiers and dates, then quoted phrases and multi-word proper names.
_ANCHORS = (
    re.compile(r"\b[A-Za-z]{1,12}[-/]\d[A-Za-z0-9/-]{0,30}\b"),
    re.compile(r"\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b"),
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}:\d{2}\b"),
    re.compile(r'[“"]([^“”"\n]{3,80})[”"]'),
    re.compile(r"\b[A-Z][a-z]{2,}(?: [A-Z][a-z]{2,}){1,3}\b"),
)


def propose_searches(evidence: Sequence[object], searched: Sequence[str], pending: Sequence[dict]) -> list[dict]:
    if len(pending) >= MAX_QUEUE:
        return []
    seen = {query_key(query) for query in searched}
    seen.update(query_key(item["query"]) for item in pending)
    proposals = []
    for citation in evidence:
        excerpt = citation.excerpt[:6000]
        for pattern in _ANCHORS:
            for match in pattern.finditer(excerpt):
                anchor = match.group(1) if match.lastindex else match.group()
                key = query_key(anchor)
                if key in seen:
                    continue
                value = {"query": anchor, "anchor": anchor,
                         "reason": "Follow a name, date, phrase, or identifier in this passage; look for corroborating or competing accounts.",
                         "support_token": citation.support_token}
                validated = validate_proposal(value, {citation.support_token: excerpt})
                if validated:
                    proposals.append(validated)
                    seen.add(key)
                if len(proposals) >= min(8, MAX_QUEUE - len(pending)):
                    return proposals
    return proposals

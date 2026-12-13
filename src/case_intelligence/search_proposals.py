"""Shared validation of cited follow-up proposals at dispatch and export."""
from __future__ import annotations

from typing import Mapping


def query_key(query: str) -> str:
    return " ".join(query.split()).casefold()


def initial_query(question: str) -> str:
    return " ".join(question.split())[:512].strip()


def validate_proposal(value: object, sources: Mapping[str, str]) -> dict | None:
    """Reject extra controls, fabricated anchors, and arbitrary query instructions."""
    if not isinstance(value, dict) or set(value) != {"query", "anchor", "reason", "support_token"}:
        return None
    if any(not isinstance(item, str) for item in value.values()):
        return None
    anchor = value["anchor"]
    excerpt = sources.get(value["support_token"], "")
    if not 3 <= len(anchor) <= 80 or anchor not in excerpt:
        return None
    if value["query"] != anchor or value["reason"] != "Follow a name, date, phrase, or identifier in this passage; look for corroborating or competing accounts.":
        return None
    return dict(value)


def valid_search_counts(step: Mapping, *, allow_repeated: bool = False) -> bool:
    """Distinguish a failed search from zero hits and an exhausted candidate set."""
    selected, new, candidates, sources, analyzed = counts = tuple(step.get(key) for key in (
        "selected_passages", "new_evidence", "candidate_passages", "candidate_sources", "analyzed_units"
    ))
    hits, outcome, status = step.get("hit_count"), step.get("retrieval_outcome"), step.get("status")
    if (not all(type(value) is int and value >= 0 for value in counts)
            or not isinstance(outcome, str) or not isinstance(status, str)
            or new > selected or (new != selected and not allow_repeated)
            or analyzed > selected or sources > candidates):
        return False
    if outcome == "unavailable":
        return (hits is None and candidates == selected == sources == 0
                and status == "retrieval_unavailable" and "answer" not in step)
    if (type(hits) is not int or hits != candidates or selected > hits
            or bool(hits) != bool(sources)):
        return False
    if not hits:
        return outcome == "zero_hits" and status == "gap" and "answer" not in step
    if not selected:
        return outcome == "no_new_evidence" and status == "duplicate" and "answer" not in step
    return (outcome == ("new_evidence" if new else "no_new_evidence")
            and status in {"supported", "gap", "needs_review"})

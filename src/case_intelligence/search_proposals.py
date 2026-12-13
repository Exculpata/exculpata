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

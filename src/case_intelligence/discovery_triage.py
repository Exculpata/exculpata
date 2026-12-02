"""Deterministic, attorney-gated discovery triage briefing generator for new productions."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from typing import Mapping

from .case_assistant_proposals import CATEGORY_LABELS, DISCLOSURE_NOTICE


@dataclass(frozen=True)
class TriageProposal:
    proposal_id: str
    category: str
    label: str
    title: str
    detail: str
    citations: tuple[Mapping[str, object], ...]
    disclosure_note: str = ""


@dataclass(frozen=True)
class DiscoveryTriageBriefing:
    matter_id: str
    generated_at: str
    missing_reference_count: int
    out_of_scope_reference_count: int
    unavailable_count: int
    inconsistency_count: int
    scoped_to_document_ids: bool
    proposals: tuple[TriageProposal, ...]


def _triage_id(category: str, title: str) -> str:
    digest = hashlib.sha256(f"triage|{category}|{title}".encode("utf-8")).hexdigest()[:16]
    return f"triage-{digest}"


def build_discovery_triage_briefing(
    backend,
    matter_id: str,
    *,
    document_ids: frozenset[str] | None = None,
    limit: int = 25,
) -> DiscoveryTriageBriefing:
    """Deterministically build cited, attorney-gated triage proposals without mutating case memory."""
    bounded = min(max(int(limit), 1), 100)
    audit = backend.audit_missing_references(matter_id, limit=bounded, document_ids=document_ids)
    incons = backend.list_witness_inconsistencies(matter_id, limit=bounded, document_ids=document_ids)

    proposals: list[TriageProposal] = []
    for entry in (audit.get("missing_references") or ()):
        if not isinstance(entry, Mapping):
            continue
        bates = str(entry.get("normalized_bates") or entry.get("cited_as") or "").strip()
        refs = tuple(r for r in (entry.get("referenced_in") or ()) if isinstance(r, Mapping))
        if not bates or not refs:
            continue
        title = f"Discovery deficiency demand: missing referenced {bates}"
        detail = (
            f"Discovery text cites {entry.get('cited_as') or bates}, which does not resolve to any "
            "admitted source in this matter. Candidate for attorney review and supplemental demand."
        )
        proposals.append(TriageProposal(
            proposal_id=_triage_id("discovery_demand", title),
            category="discovery_demand",
            label=CATEGORY_LABELS["discovery_demand"],
            title=title[:150],
            detail=detail,
            citations=refs,
        ))

    unavail_sources = [u for u in (audit.get("unavailable_sources") or ()) if isinstance(u, Mapping)]
    if unavail_sources:
        sample_names = ", ".join(str(u.get("source_name") or u.get("document_id") or "") for u in unavail_sources[:5])
        title = f"Investigation plan: {len(unavail_sources)} unsearchable or pending source(s) require follow-up"
        detail = (
            f"Unready sources detected ({sample_names}). Review OCR/extraction status or request "
            "readable replacement copies before relying on text search completeness."
        )
        unavail_refs = tuple(
            {
                "document_id": str(u.get("document_id") or ""),
                "source_name": str(u.get("source_name") or ""),
                "location": f"Status: {u.get('state') or 'unavailable'}",
            }
            for u in unavail_sources[:10]
            if u.get("document_id")
        )
        if unavail_refs:
            proposals.append(TriageProposal(
                proposal_id=_triage_id("investigation_plan", title),
                category="investigation_plan",
                label=CATEGORY_LABELS["investigation_plan"],
                title=title[:150],
                detail=detail,
                citations=unavail_refs,
            ))

    for item in (incons.get("inconsistencies") or ()):
        if not isinstance(item, Mapping):
            continue
        first = item.get("first")
        second = item.get("second")
        refs = tuple(
            {
                "document_id": str(p.get("document_id") or ""),
                "source_name": str(p.get("source_name") or ""),
                "location": str(p.get("location") or ""),
                "source_version_id": str(p.get("source_version_id") or ""),
            }
            for p in (first, second)
            if isinstance(p, Mapping) and p.get("document_id") and p.get("location")
        )
        if not refs:
            continue
        comparison = str(item.get("comparison") or "detail").strip()
        title = f"Statement difference ({comparison}) — candidate for attorney review"
        detail = str(item.get("note") or "Attributed accounts contain a surface difference requiring review.")
        proposals.append(TriageProposal(
            proposal_id=_triage_id("disclosure_review", f"{title}|{item.get('candidate_id') or ''}"),
            category="disclosure_review",
            label=CATEGORY_LABELS["disclosure_review"],
            title=title[:150],
            detail=detail,
            citations=refs,
            disclosure_note=DISCLOSURE_NOTICE,
        ))

    return DiscoveryTriageBriefing(
        matter_id=matter_id,
        generated_at=datetime.now(timezone.utc).isoformat(),
        missing_reference_count=int(audit.get("missing_reference_count") or 0),
        out_of_scope_reference_count=int(audit.get("out_of_scope_reference_count") or 0),
        unavailable_count=int(audit.get("unavailable_count") or 0),
        inconsistency_count=int(incons.get("count") or 0),
        scoped_to_document_ids=document_ids is not None,
        proposals=tuple(proposals[:bounded]),
    )

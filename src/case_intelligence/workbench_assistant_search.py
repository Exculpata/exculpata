"""Hybrid evidence search and email attachment adapters for WorkbenchToolBackend."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Callable

from .case_assistant_tools import AssistantToolError, SearchHit, SearchResponse, SourcePage, SourceReadResult
from .extended_extract import extract_email_attachments
from .pilot_uploads import EMAIL_MEDIA_TYPES
from .review_bench_v2 import Candidate
from .workbench_search import resolve_email_attachment_for_review, run_evidence_search


def hybrid_search_discovery(
    bench,
    matter,
    query: str,
    *,
    limit: int,
    offset: int,
    document_ids: frozenset[str] | None,
    remember_citation: Callable[[object], None],
    unit_citation: Callable[[object, object, object, int, object], object] | None = None,
) -> SearchResponse:
    """Run hybrid evidence search (including attachments and multi-term queries) with fallback to bench.search."""
    if offset >= 20:
        raise AssistantToolError(
            "Hybrid search returns at most the top 20 ranked passages; use mode='exact' for paginated exhaustive search."
        )
    fetch_limit = min(offset + limit + 1, 20)
    result: list[SearchHit] = []
    matter_search = getattr(bench, "matter_search", None)
    if matter_search is not None:
        search_res = run_evidence_search(
            bench,
            matter,
            query,
            limit=fetch_limit,
            document_ids=document_ids,
        )
        store = bench.source_store(matter)
        citation_fn = getattr(bench, "_citation", None)
        with store._lock:
            for lead in search_res.leads:
                try:
                    doc = store.get(lead.document_id)
                except KeyError:
                    doc = None
                if doc is not None and callable(citation_fn):
                    if lead.attachment_name:
                        digest = lead.excerpt_digest or hashlib.sha256(lead.excerpt.encode("utf-8")).hexdigest()
                        candidate = Candidate(
                            matter_id=matter.matter_id,
                            document_id=doc.document_id,
                            chunk_id=f"attachment-{lead.attachment_part_index}-{lead.unit_ordinal or 1}",
                            source_name=doc.display_name,
                            page_number=max(int(lead.page_number or 1), 1),
                            text=lead.full_text or lead.excerpt,
                            score=float(lead.score),
                            source_version_id=lead.source_version_id or doc.version_id,
                            excerpt_digest=digest,
                            evidence_kind=lead.evidence_kind or "attachment",
                            location_label=lead.location,
                        )
                        remember_citation(citation_fn(matter, candidate, store=store))
                    elif unit_citation is not None and lead.unit_ordinal > 0:
                        units = doc.parsed_units()
                        if 1 <= lead.unit_ordinal <= len(units):
                            unit = units[lead.unit_ordinal - 1]
                            remember_citation(unit_citation(matter, store, doc, lead.unit_ordinal, unit))
                result.append(
                    SearchHit(
                        lead.document_id,
                        lead.source_name,
                        lead.location,
                        lead.excerpt,
                        float(lead.score),
                        lead.source_version_id,
                        lead.excerpt_digest,
                        lead.evidence_kind,
                    )
                )
    if not result:
        citations = bench.search(matter, query, limit=fetch_limit, document_ids=document_ids)
        for wc in citations:
            remember_citation(wc)
            result.append(
                SearchHit(
                    wc.document_id,
                    wc.source_name,
                    wc.location,
                    wc.excerpt,
                    1.0,
                    wc.source_version_id,
                    wc.excerpt_digest,
                    wc.evidence_kind,
                )
            )
    sliced = tuple(result[offset : offset + limit])
    hit_hybrid_cap = len(result) == 20 and (offset + len(sliced)) >= 20
    has_more = (offset + len(sliced) < len(result)) or hit_hybrid_cap
    return SearchResponse(hits=sliced, total_matches=len(result), offset=offset, has_more=has_more)


def email_attachment_manifest(store, doc) -> list[dict[str, object]]:
    """Return extracted attachment manifest entries for a retained email source."""
    if getattr(doc, "media_type", "") not in EMAIL_MEDIA_TYPES or not getattr(doc, "stored_name", ""):
        return []
    try:
        verified_path = Path(store.source_path(doc.document_id, verify_digest=True))
        extracted = extract_email_attachments(verified_path)
    except (KeyError, OSError, ValueError):
        return []
    return [
        {
            "filename": att.filename,
            "media_type": att.media_type,
            "part_index": att.part_index,
            "section_count": len(att.sections),
        }
        for att in extracted.attachments
    ]


def read_email_attachment_source(
    bench,
    matter,
    store,
    doc,
    attachment: str,
    *,
    start_page: int = 1,
    end_page: int | None = None,
    remember_citation: Callable[[object], None] | None = None,
) -> SourceReadResult:
    """Read extracted text sections from one named email attachment with anchored source citations."""
    att_name = attachment.strip()
    if not att_name:
        raise AssistantToolError("Attachment name cannot be empty.")
    matched = resolve_email_attachment_for_review(bench, matter, doc, att_name)
    if matched is None and getattr(doc, "media_type", "") in EMAIL_MEDIA_TYPES and getattr(doc, "stored_name", ""):
        try:
            verified_path = Path(store.source_path(doc.document_id, verify_digest=True))
            extracted = extract_email_attachments(verified_path)
            target_cf = att_name.casefold()
            matched = next(
                (item for item in extracted.attachments if item.filename.strip().casefold() == target_cf),
                None,
            )
        except (KeyError, OSError, ValueError) as exc:
            raise AssistantToolError(f"Could not inspect attachments for source {doc.document_id}: {exc}") from exc
    if matched is None:
        raise AssistantToolError(f"Attachment {att_name!r} was not found in email source {doc.display_name!r}.")
    total_sections = len(matched.sections)
    stop = total_sections if end_page is None else min(end_page, total_sections)
    citation_fn = getattr(bench, "_citation", None)
    pages: list[SourcePage] = []
    for idx, sec in enumerate(matched.sections, 1):
        if idx < start_page or idx > stop:
            continue
        sec_label = str(getattr(sec, "label", "") or "").strip()
        loc = f"Attachment {matched.filename} — {sec_label}" if sec_label else f"Attachment {matched.filename}, section {idx}"
        sec_text = str(getattr(sec, "text", "") or "")
        sec_digest = hashlib.sha256(sec_text.encode("utf-8")).hexdigest()
        if callable(citation_fn) and remember_citation is not None:
            candidate = Candidate(
                matter_id=matter.matter_id,
                document_id=doc.document_id,
                chunk_id=f"attachment-{matched.part_index}-{idx}",
                source_name=doc.display_name,
                page_number=idx,
                text=sec_text,
                score=1.0,
                source_version_id=doc.version_id,
                excerpt_digest=sec_digest,
                evidence_kind="attachment",
                location_label=loc,
            )
            remember_citation(citation_fn(matter, candidate, store=store))
        pages.append(SourcePage(idx, loc, sec_text, doc.version_id, sec_digest))
    return SourceReadResult(doc.document_id, doc.display_name, total_sections, tuple(pages))

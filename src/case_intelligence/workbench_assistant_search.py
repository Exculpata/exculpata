"""Hybrid evidence search and email attachment adapters for WorkbenchToolBackend."""
from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
import re
from typing import Callable

from .case_assistant_tools import AssistantToolError, SearchHit, SearchResponse, SourcePage, SourceReadResult
from .extended_extract import extract_email_attachments
from .pilot_uploads import EMAIL_MEDIA_TYPES, PilotUnit
from .review_bench_v2 import Candidate
from .workbench_search import resolve_email_attachment_for_review, run_evidence_search

_ATTACHMENT_CHUNK_RE = re.compile(r"^attachment-(\d+)-(\d+)$")


def _attachment_candidate(matter, doc, att, idx: int, sec) -> tuple[Candidate, str]:
    sec_label = str(getattr(sec, "label", "") or "").strip()
    loc = f"Attachment {att.filename} — {sec_label}" if sec_label else f"Attachment {att.filename}, section {idx}"
    sec_text = str(getattr(sec, "text", "") or "")
    sec_digest = hashlib.sha256(sec_text.encode("utf-8")).hexdigest()
    candidate = Candidate(
        matter_id=matter.matter_id,
        document_id=doc.document_id,
        chunk_id=f"attachment-{att.part_index}-{idx}",
        source_name=doc.display_name,
        page_number=idx,
        text=sec_text,
        score=1.0,
        source_version_id=doc.version_id,
        excerpt_digest=sec_digest,
        evidence_kind="attachment",
        location_label=loc,
    )
    return candidate, sec_digest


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
        candidate, sec_digest = _attachment_candidate(matter, doc, matched, idx, sec)
        loc = str(candidate.location_label or f"Attachment {matched.filename}, section {idx}")
        if callable(citation_fn) and remember_citation is not None:
            remember_citation(citation_fn(matter, candidate, store=store))
        pages.append(SourcePage(idx, loc, candidate.text, doc.version_id, sec_digest))
    return SourceReadResult(doc.document_id, doc.display_name, total_sections, tuple(pages))


def current_attachment_workflow_citation(bench, matter, document, citation, store):
    """Re-resolve an email attachment citation against the current digest-verified source."""
    if document.state != "ready" or document.version_id != citation.source_version_id:
        return None
    if getattr(document, "media_type", "") not in EMAIL_MEDIA_TYPES or not getattr(document, "stored_name", ""):
        return None
    match = _ATTACHMENT_CHUNK_RE.fullmatch(str(citation.chunk_id or ""))
    if not match:
        return None
    part_index = int(match.group(1))
    section_idx = int(match.group(2))
    if section_idx < 1 or citation.unit_number != section_idx:
        return None
    try:
        verified_path = Path(store.source_path(document.document_id, verify_digest=True))
        extracted = extract_email_attachments(verified_path)
    except (KeyError, OSError, ValueError):
        return None
    att = next((item for item in extracted.attachments if item.part_index == part_index), None)
    if att is None or not (1 <= section_idx <= len(att.sections)):
        return None
    candidate, _sec_digest = _attachment_candidate(matter, document, att, section_idx, att.sections[section_idx - 1])
    current = bench._citation(matter, candidate, store)
    if (
        citation.support_token in bench._support_tokens(candidate)
        and current.chunk_id == citation.chunk_id
        and current.excerpt_digest == citation.excerpt_digest
        and current.excerpt == citation.excerpt
        and current.evidence_kind == citation.evidence_kind
    ):
        return replace(
            current,
            support_token=citation.support_token,
            href=f"/matters/{matter.slug}?support={citation.support_token}#support-pane",
        )
    return None


def find_attachment_support(bench, matter, store, token: str):
    """Resolve an email attachment support token for SupportView after digest verification."""
    for doc in store.ready_documents():
        if getattr(doc, "media_type", "") not in EMAIL_MEDIA_TYPES or not getattr(doc, "stored_name", ""):
            continue
        try:
            verified_path = Path(store.source_path(doc.document_id, verify_digest=True))
            extracted = extract_email_attachments(verified_path)
        except (KeyError, OSError, ValueError):
            continue
        for att in extracted.attachments:
            for idx, sec in enumerate(att.sections, 1):
                candidate, _sec_digest = _attachment_candidate(matter, doc, att, idx, sec)
                if token in bench._support_tokens(candidate):
                    unit = PilotUnit(
                        number=idx,
                        text=candidate.text,
                        excerpt_digest=candidate.excerpt_digest,
                        location_label=candidate.location_label,
                    )
                    return doc, (unit,), 0
    raise KeyError(token)


def find_secondary_support(bench, matter, store, token: str):
    """Resolve visual page citations and email attachment citations for SupportView."""
    from .workbench_assistant_vision import find_visual_support

    try:
        return find_visual_support(bench, matter, store, token)
    except KeyError:
        return find_attachment_support(bench, matter, store, token)

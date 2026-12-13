"""Hybrid evidence search and email attachment adapters for WorkbenchToolBackend."""
from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
import re
from typing import Callable

from .case_assistant_tools import AssistantToolError, SearchHit, SearchResponse, SourcePage, SourceReadResult
from .extended_extract import extract_email_attachments
from .upload_contracts import EMAIL_MEDIA_TYPES
from .pilot_records import PilotUnit
from .retrieval_candidates import Candidate
from .workbench_search import resolve_email_attachment_for_review, run_evidence_search

_ATTACHMENT_CHUNK_RE = re.compile(r"^attachment-(\d+)-(\d+)$")


def _attachment_candidate(matter, doc, att, idx: int, sec) -> tuple[Candidate, str]:
    sec_label = str(getattr(sec, "label", "") or "").strip()
    loc = (
        f"Attachment {att.filename} (part {att.part_index}) · {sec_label}"
        if sec_label
        else f"Attachment {att.filename} (part {att.part_index}), section {idx}"
    )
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


def _build_attachment_citation(bench, matter, store, candidate, citation_fn=None):
    fn = citation_fn if callable(citation_fn) else getattr(bench, "_citation", None)
    if not callable(fn):
        return None
    wc = fn(matter, candidate, store=store)
    loc = str(candidate.location_label or "").strip()
    if loc and getattr(wc, "location", "") != loc:
        wc = replace(wc, location=loc)
    return wc


def _resolve_hybrid_attachment_citation(bench, matter, store, doc, lead, citation_fn):
    """Resolve an email attachment hybrid lead to its authoritative WorkbenchCitation."""
    if getattr(doc, "media_type", "") not in EMAIL_MEDIA_TYPES or not getattr(doc, "stored_name", ""):
        return None
    att_name = str(getattr(lead, "attachment_name", "") or "").strip()
    part_index = int(getattr(lead, "attachment_part_index", 0) or 0)
    matched_att = (
        resolve_email_attachment_for_review(
            bench,
            matter,
            doc,
            att_name,
            attachment_part=part_index,
        )
        if att_name
        else None
    )
    if matched_att is None:
        try:
            verified_path = Path(store.source_path(doc.document_id, verify_digest=True))
            extracted = extract_email_attachments(verified_path)
        except (KeyError, OSError, ValueError):
            return None
        if part_index > 0:
            matched_att = next(
                (
                    item
                    for item in extracted.attachments
                    if item.part_index == part_index
                    and (not att_name or item.filename.strip().casefold() == att_name.casefold())
                ),
                None,
            )
        elif att_name:
            target_cf = att_name.casefold()
            matched_att = next(
                (item for item in extracted.attachments if item.filename.strip().casefold() == target_cf),
                None,
            )
    if matched_att is None or not matched_att.sections:
        return None
    chosen: tuple[int, object] | None = None
    row_number = getattr(lead, "row_number", None)
    if isinstance(row_number, int) and not isinstance(row_number, bool) and row_number > 0:
        row_prefix = f"Row {row_number}:"
        target_sheet = str(getattr(lead, "sheet_name", "") or "").strip().casefold()
        for idx, sec in enumerate(matched_att.sections, 1):
            sec_label = str(getattr(sec, "label", "") or "").strip()
            sec_sheet = sec_label.split(", rows ", 1)[0].strip().casefold()
            if target_sheet and sec_sheet and sec_sheet != target_sheet:
                continue
            sec_lines = str(getattr(sec, "text", "") or "").splitlines()
            if any(line.startswith(row_prefix) for line in sec_lines):
                chosen = (idx, sec)
                break
        if chosen is None:
            return None
    else:
        lead_digest = str(getattr(lead, "excerpt_digest", "") or "").strip()
        snippet = str(getattr(lead, "full_text", "") or getattr(lead, "excerpt", "") or "").strip()
        lead_loc = str(getattr(lead, "location", "") or "").strip()
        lead_sec_label = lead_loc.split(" · ", 1)[1].strip() if " · " in lead_loc else ""
        if lead_digest:
            for idx, sec in enumerate(matched_att.sections, 1):
                sec_text = str(getattr(sec, "text", "") or "")
                sec_label = str(getattr(sec, "label", "") or "").strip()
                sec_digest = hashlib.sha256(sec_text.encode("utf-8")).hexdigest()
                if sec_digest == lead_digest and (not lead_sec_label or sec_label == lead_sec_label):
                    chosen = (idx, sec)
                    break
        if chosen is None and lead_sec_label:
            for idx, sec in enumerate(matched_att.sections, 1):
                sec_label = str(getattr(sec, "label", "") or "").strip()
                sec_text = str(getattr(sec, "text", "") or "")
                if sec_label == lead_sec_label and (not snippet or snippet in sec_text):
                    chosen = (idx, sec)
                    break
        if chosen is None and snippet:
            for idx, sec in enumerate(matched_att.sections, 1):
                if snippet in str(getattr(sec, "text", "") or ""):
                    chosen = (idx, sec)
                    break
        if chosen is None:
            return None
    section_idx, sec = chosen
    candidate, _sec_digest = _attachment_candidate(matter, doc, matched_att, section_idx, sec)
    return _build_attachment_citation(bench, matter, store, candidate, citation_fn=citation_fn)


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
                wc = None
                if doc is not None and callable(citation_fn):
                    if lead.attachment_name:
                        wc = _resolve_hybrid_attachment_citation(bench, matter, store, doc, lead, citation_fn)
                    elif unit_citation is not None and lead.unit_ordinal > 0:
                        units = doc.parsed_units()
                        if 1 <= lead.unit_ordinal <= len(units):
                            unit = units[lead.unit_ordinal - 1]
                            wc = unit_citation(matter, store, doc, lead.unit_ordinal, unit)
                if wc is None:
                    continue
                remember_citation(wc)
                result.append(
                    SearchHit(
                        wc.document_id,
                        wc.source_name,
                        wc.location,
                        lead.excerpt or wc.excerpt,
                        float(lead.score),
                        wc.source_version_id,
                        wc.excerpt_digest,
                        wc.evidence_kind,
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
        wc = _build_attachment_citation(bench, matter, store, candidate, citation_fn=citation_fn)
        if wc is not None:
            if remember_citation is not None:
                remember_citation(wc)
            loc = wc.location
            version_id = wc.source_version_id
            digest = wc.excerpt_digest
        else:
            loc = str(candidate.location_label or f"Attachment {matched.filename} (part {matched.part_index}), section {idx}")
            version_id = doc.version_id
            digest = sec_digest
        pages.append(SourcePage(idx, loc, candidate.text, version_id, digest))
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
    current = _build_attachment_citation(bench, matter, store, candidate)
    if current is None:
        return None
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


def _attachment_candidates(matter, store, doc):
    if doc.media_type not in EMAIL_MEDIA_TYPES or not doc.stored_name or doc.state != "ready":
        return
    try:
        verified_path = Path(store.source_path(doc.document_id, verify_digest=True))
        extracted = extract_email_attachments(verified_path)
    except (KeyError, OSError, ValueError):
        return
    for att in extracted.attachments:
        for idx, sec in enumerate(att.sections, 1):
            yield _attachment_candidate(matter, doc, att, idx, sec)[0]


def secondary_note_candidate(bench, matter, store, doc, token: str, number: int) -> Candidate | None:
    """Recover the actual image or attachment identity, never its parent document's first chunk."""
    from .workbench_assistant_vision import (
        MAX_PDF_SOURCE_BYTES, MAX_PHOTO_INSPECT_BYTES, MAX_TIFF_BYTES,
        _MAX_VISUAL_SUPPORT_PAGES, _VISUAL_MEDIA_TYPES, _load_verified_original_bytes, _visual_candidate,
    )

    if doc.media_type in _VISUAL_MEDIA_TYPES and doc.digest:
        pages = doc.page_count if doc.media_type in {"application/pdf", "image/tiff"} else 1
        if 1 <= number <= min(max(pages or 1, 1), _MAX_VISUAL_SUPPORT_PAGES):
            candidate = _visual_candidate(matter, doc, number)
            if token in bench._support_tokens(candidate):
                limit = {"application/pdf": MAX_PDF_SOURCE_BYTES, "image/tiff": MAX_TIFF_BYTES}
                raw, _ = _load_verified_original_bytes(
                    bench, store, doc, max_bytes=limit.get(doc.media_type, MAX_PHOTO_INSPECT_BYTES)
                )
                return candidate if raw is not None else None
    for candidate in _attachment_candidates(matter, store, doc):
        if candidate.page_number == number and token in bench._support_tokens(candidate):
            return candidate
    return None


def find_attachment_support(bench, matter, store, token: str):
    """Resolve an email attachment support token for SupportView after digest verification."""
    for doc in store.ready_documents():
        for candidate in _attachment_candidates(matter, store, doc):
            if token in bench._support_tokens(candidate):
                unit = PilotUnit(
                    number=candidate.page_number,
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

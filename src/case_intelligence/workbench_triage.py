"""Read scoped, digest-checked units without retaining scanned text in the tool cache."""
from __future__ import annotations

import hashlib

from .case_assistant_calculations import AssistantAccessError
from .discovery_triage import TriageSpan
from .extended_extract import extract_email_attachments
from .upload_contracts import EMAIL_MEDIA_TYPES
from .workbench_assistant_search import _attachment_candidate


def _ref(bench, candidate):
    return {
        "document_id": candidate.document_id, "source_name": candidate.source_name,
        "location": candidate.location_label if candidate.chunk_id.startswith("attachment-") else candidate.citation,
        "source_version_id": candidate.source_version_id, "excerpt_digest": candidate.excerpt_digest,
        "support_token": bench._support_token(candidate),
    }


def _blank_gap(first, last, anchor):
    label = f"Page {first}" if first == last else f"Pages {first}–{last}"
    return TriageSpan(anchor, gap=f"{label} has no searchable text. The citation anchors the adjacent passage. "
                      "Check the original for a blank page, scan, or redaction.")


def _spans(backend, matter, store, doc):
    backend.verify_original(matter.matter_id, doc.document_id)
    previous = None
    physical = 0
    paged = doc.media_type == "application/pdf"
    for ordinal, unit in enumerate(doc.iter_parsed_units(), 1):
        if hashlib.sha256(unit.text.encode()).hexdigest() != unit.excerpt_digest:
            raise ValueError("Changed extraction digest")
        candidate = backend.bench._candidate(matter, doc, unit, ordinal)
        ref = _ref(backend.bench, candidate)
        if paged and unit.number > physical + 1:
            yield _blank_gap(physical + 1, unit.number - 1, previous or ref)
        physical = unit.number
        previous = ref
        yield TriageSpan(ref, text=unit.text)
    if paged and previous and physical < doc.page_count:
        yield _blank_gap(physical + 1, doc.page_count, previous)
    if doc.media_type in EMAIL_MEDIA_TYPES and doc.stored_name:
        extracted = extract_email_attachments(store.source_path(doc.document_id, verify_digest=True))
        backend.verify_original(matter.matter_id, doc.document_id)
        for attachment in extracted.attachments:
            for index, section in enumerate(attachment.sections, 1):
                candidate, _ = _attachment_candidate(matter, doc, attachment, index, section)
                yield TriageSpan(_ref(backend.bench, candidate), text=candidate.text)
        for part in extracted.unsearched:
            if previous:
                yield TriageSpan(previous, gap=f"Unsearched attachment {part.filename} (part {part.part_index}). "
                                 "The citation anchors its parent email.")
    if not previous:
        raise ValueError("No readable evidence units")


def triage_spans(backend, matter_id, document_ids):
    """Use the existing source guard. Confirm live membership on entry, reads and exit."""
    if not backend.authorize(matter_id, backend.actor_id):
        raise AssistantAccessError("Matter access denied.")
    matter = backend.bench._matter_by_id(matter_id)
    store = backend.bench.source_store(matter)
    with store.mutation_guard():
        for doc in store.documents.values():
            if document_ids is not None and doc.document_id not in document_ids:
                continue
            if doc.state != "ready":
                continue
            try:
                yield from _spans(backend, matter, store, doc)
            except AssistantAccessError:
                raise
            except (ValueError, RuntimeError, OSError, KeyError):
                ref = {
                    "document_id": doc.document_id, "source_version_id": doc.version_id,
                    "source_name": doc.display_name, "location": "Source status",
                }
                yield TriageSpan(ref, gap="Original or extraction unavailable. Recheck the source before relying on it.")
        if not backend.authorize(matter_id, backend.actor_id):
            raise AssistantAccessError("Matter access denied.")

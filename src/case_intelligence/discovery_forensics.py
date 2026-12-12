"""One read-only local artifact inspection shared by matter tools and reviewers."""
from __future__ import annotations

import hashlib
from pathlib import Path
import struct
from zipfile import BadZipFile

from .container_evidence import (
    MAX_CHILDREN, MAX_DEPTH, MAX_EXPANDED, MAX_MEMBER, _signature, inventory, scanned,
)
from .document_forensics import image_review, pdf_review
from .recording_forensics import DEMUX, align_streams, inspect_pcm, recording_review, table_alignment

__all__ = ["align_streams", "inspect_pcm", "inspect_artifact", "inspect_document", "materialize_child"]

MAX_INSPECT_BYTES = 64 * 1024**2


def _report(digest: str, occurrence: str = "", issue: str = "") -> dict:
    return dict(
        sha256=digest, occurrence=occurrence or digest, revision="local-inspection-v1",
        status="withheld" if issue else "complete", classification="review lead",
        findings=[], children=[], gaps=[issue] if issue else [],
    )


def inspect_artifact(
    name: str, raw: bytes, *, scanner=None, scan_required: bool = True, max_depth: int = MAX_DEPTH,
    max_expanded_bytes: int = MAX_EXPANDED, max_children: int = MAX_CHILDREN,
) -> dict:
    """Inspect supplied bytes. Matter callers must use inspect_document for admission."""
    return _inspect(name, raw, scanner, scan_required, max_depth, max_expanded_bytes, max_children)


def _inspect(name, raw, scanner, scan_required, max_depth, max_expanded_bytes, max_children,
             *, occurrence="", selected=None):
    for value, cap in ((max_depth, MAX_DEPTH), (max_expanded_bytes, MAX_EXPANDED), (max_children, MAX_CHILDREN)):
        if type(value) is not int or not 1 <= value <= cap:
            raise ValueError("Unsupported container budget")
    if not isinstance(raw, bytes) or type(scan_required) is not bool:
        raise ValueError("Original bytes and an explicit scan policy are required")
    digest = hashlib.sha256(raw).hexdigest()
    suffix = Path(name).suffix.casefold()
    if len(raw) > MAX_INSPECT_BYTES or (suffix == ".eml" and len(raw) > MAX_MEMBER):
        return _report(digest, occurrence, "inspection_size_limit")
    if scan_required and not scanned(raw, digest, scanner):
        return _report(digest, occurrence, "scan_unverified")
    report = _report(digest, occurrence)
    findings, gaps = report["findings"], report["gaps"]
    try:
        if not _signature(suffix, raw):
            return _report(digest, occurrence, "unsupported_or_mismatched_type")
        if suffix in (".eml", ".zip", ".tar"):
            inventory(suffix, raw, report, scanner=scanner, scan_required=scan_required,
                      max_depth=max_depth, max_expanded_bytes=max_expanded_bytes,
                      max_children=max_children, selected=selected)
        elif suffix in DEMUX:
            recording_review(suffix, raw, findings, gaps)
        elif suffix in (".csv", ".tsv"):
            result = table_alignment(suffix, raw, digest)
            if result is None:
                report["status"] = "not_applicable"
                gaps.append("no_explicit_stream_calibrations")
            else:
                report["alignment"] = result
                gaps.extend(result["gaps"])
                for stream, (early, late) in result["offsets"].items():
                    findings.append(dict(kind="clock_calibration", stream=stream,
                                         minimum_offset_ms=early, maximum_offset_ms=late))
        elif suffix == ".pdf":
            pdf_review(raw, findings, gaps)
        elif suffix in (".jpg", ".jpeg", ".tif", ".tiff"):
            image_review(raw, findings, gaps)
        else:
            gaps.append("no_forensic_detector_for_this_format")
    except (ArithmeticError, AttributeError, BadZipFile, IndexError, KeyError, OSError, TypeError, ValueError, struct.error):
        gaps.append("inspection_incomplete")
    for row in [report, *report["children"]]:
        for item in row["findings"]:
            item.update(sha256=row["sha256"], occurrence=row["occurrence"])
    if report["status"] == "complete" and gaps:
        report["status"] = "partial"
    return report


def _document_report(store, doc, selected=None):
    doc_id, version, digest = doc.document_id, doc.version_id, doc.digest
    occurrence = hashlib.sha256(f"{doc_id}:{version}:{digest}".encode()).hexdigest()
    identity = dict(document_id=doc_id, source_version_id=version)

    def unavailable(issue):
        return {**_report(digest, occurrence, issue), **identity}

    if doc.origin != "upload" or not digest:
        return unavailable("stored_original_required")
    if doc.size > MAX_INSPECT_BYTES:
        return unavailable("inspection_size_limit")
    try:
        with store.mutation_guard():
            if store.get(doc_id) is not doc:
                return unavailable("original_changed")
            source = store.source_path(doc_id, verify_digest=True)
            raw = store._read_regular_file(source, MAX_INSPECT_BYTES)
            if hashlib.sha256(raw).hexdigest() != digest:
                return unavailable("original_changed")
            name = doc.display_name
            required = store._scan_required(Path(name).suffix.casefold())
        report = _inspect(name, raw, store.malware_scanner, required, MAX_DEPTH, MAX_EXPANDED,
                          MAX_CHILDREN, occurrence=occurrence, selected=selected)
        with store.mutation_guard():
            current = store.get(doc_id)
            if current.version_id != version or current.digest != digest:
                return unavailable("original_changed")
            store.source_path(doc_id, verify_digest=True)
        return {**report, **identity}
    except (KeyError, OSError, RuntimeError, ValueError):
        return unavailable("original_changed")


def inspect_document(store, document) -> dict:
    """Inspect one authorized upload, rechecking the original before returning."""
    return _document_report(store, document)


def materialize_child(store, document, occurrence: str) -> tuple[dict, bytes]:
    """Re-resolve a member by occurrence, never by a client-controlled path."""
    selected = {"occurrence": occurrence}
    result = _document_report(store, document, selected)
    if result["status"] == "withheld" or "row" not in selected:
        raise ValueError("Member unavailable")
    graph = {item["occurrence"]: item for item in result["children"]}
    cursor = selected["row"]
    while cursor is not result:
        if cursor["status"] != "admitted":
            raise ValueError("Unverified parent")
        cursor = graph.get(cursor["parent_occurrence"], result)
    return selected["row"], selected["data"]

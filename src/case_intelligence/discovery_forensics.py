"""One read-only local artifact inspection shared by matter tools and reviewers."""
from __future__ import annotations

import hashlib
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from .bank_statements import interests, statement
from .carrier_records import carrier
from .discovery_formats import ARCHIVE_MEDIA_TYPES
from .container_evidence import (
    MAX_CHILDREN, MAX_DEPTH, MAX_EXPANDED, MAX_MEMBER, _signature, inventory, scanned,
)
from .docx_extract import office_review
from .document_forensics import image_review, pdf_review
from .mobile_extract import mobile_records
from .pdf_revisions import revision_review
from .recording_forensics import DEMUX, align_streams, inspect_pcm, recording_review, table_alignment
from .source_tables import PDFTable, table_rows
from .tiff_pages import scan_review
from .source_admission import scan_verified_upload
from .upload_contracts import MAX_MEDIA_FILE_BYTES, MEDIA_TYPES

__all__ = ["align_streams", "inspect_pcm", "inspect_artifact", "inspect_document", "materialize_child"]

MAX_INSPECT_BYTES = 64 * 1024**2


def _compile_rows(rows, report):
    calls = carrier(rows, report["sha256"])
    if calls is not None:
        _events("carrier", calls, report)
    positions = interests(rows, report["sha256"])
    if positions is not None:
        report["interests"] = positions
        for gap in positions["gaps"]:
            report["gaps"].append(f"ownership at page {gap['page']} row {gap['row']}: {gap['reason']}")
    ledger = statement(rows, report["sha256"])
    if ledger is None:
        return positions is not None or calls is not None
    report["statement"] = ledger
    for page in ledger["pages"]:
        report["findings"].append(dict(kind="statement_balance", **page))
    for gap in ledger["gaps"]:
        report["gaps"].append(f"accounting_discontinuity at page {gap['page']} row {gap['row']}: {gap['reason']}")
    return True


def _events(kind, records, report):
    report[kind] = records
    for gap in records["gaps"]:
        report["gaps"].append(f"{kind} {gap.get('locator', 'row ' + str(gap['row']))}: {gap['reason']}")
    report["findings"].append(dict(kind=f"{kind}_observations", count=len(records["events"])))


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
    limit = MAX_MEDIA_FILE_BYTES if suffix in DEMUX else MAX_INSPECT_BYTES
    if len(raw) > limit or (suffix == ".eml" and len(raw) > MAX_MEMBER):
        return _report(digest, occurrence, "inspection_size_limit")
    if scan_required and not scanned(raw, digest, scanner):
        return _report(digest, occurrence, "scan_unverified")
    report = _report(digest, occurrence)
    findings, gaps = report["findings"], report["gaps"]
    try:
        if not _signature(suffix, raw):
            return _report(digest, occurrence, "unsupported_or_mismatched_type")
        if suffix == ".eml" or suffix in ARCHIVE_MEDIA_TYPES:
            inventory(suffix, raw, report, scanner=scanner, scan_required=scan_required,
                      max_depth=max_depth, max_expanded_bytes=max_expanded_bytes,
                      max_children=max_children, selected=selected)
        elif suffix in DEMUX:
            report["tracks"] = recording_review(suffix, raw, findings, gaps)
        elif suffix in (".docx", ".pptx"):
            office_review(raw, suffix, report)
        elif suffix in (".xml", ".html", ".sqlite"):
            _events("mobile", mobile_records(suffix, raw, digest), report)
        elif suffix in (".csv", ".tsv", ".xlsx"):
            result = table_alignment(suffix, raw, digest) if suffix != ".xlsx" else None
            if result is None and not _compile_rows(table_rows(suffix, raw), report):
                report["status"] = "not_applicable"
                gaps.append("no_explicit_stream_calibrations" if suffix != ".xlsx" else "no_recognized_tables")
            elif result is not None:
                report["alignment"] = result
                gaps.extend(result["gaps"])
                for stream, (early, late) in result["offsets"].items():
                    model = result.get("streams", {}).get(stream, {})
                    findings.append(dict(kind="clock_calibration", stream=stream,
                                         minimum_offset_ms=early, maximum_offset_ms=late,
                                         **({"rate_ppm": model["exact_ppm"]} if model else {})))
        elif suffix == ".pdf":
            history = revision_review(raw)
            report["revisions"] = history["revisions"]
            findings.extend(history["findings"])
            gaps.extend(history["gaps"])
            table = PDFTable()
            report["coverage"] = pdf_review(raw, findings, gaps, total=history["total_pages"], collect=table)
            if table.truncated:
                gaps.append("statement_review_budget_exceeded")
            _compile_rows(table.rows, report)
        elif suffix in (".jpg", ".jpeg", ".tif", ".tiff"):
            if suffix in (".tif", ".tiff"):
                scan_review(raw, report)
            image_review(raw, findings, gaps)
        else:
            gaps.append("no_forensic_detector_for_this_format")
    except (ArithmeticError, AttributeError, BadZipFile, IndexError, KeyError, OSError, TypeError, ValueError, struct.error):
        gaps.append("inspection_incomplete")
    return _finish(report)


def _finish(report):
    for row in [report, *report["children"]]:
        for item in row["findings"]:
            item.update(sha256=row["sha256"], occurrence=row["occurrence"])
    if report["status"] == "complete" and report["gaps"]:
        report["status"] = "partial"
    return report


def _stored_recording(store, source, size, digest, suffix, required, occurrence):
    # Decode from a private, hash-verified copy inside managed matter storage.
    # Never write up to 5 GiB to /tmp or retain a full recording as Python bytes.
    from .upload_contracts import UploadProblem

    staging = getattr(store, "forensic_staging", None)
    if (getattr(store, "_read_only", False) or staging is None
            or staging.is_symlink() or not staging.is_dir()):
        return _report(digest, occurrence, "recording_staging_unavailable")
    try:
        with store.reserve_forensic_space(size, "recording inspection"):
            with TemporaryDirectory(prefix="exculpata-recording-", dir=staging) as temp:
                Path(temp).chmod(0o700)
                path = Path(temp) / "recording"
                store._copy_resumable_source(source, path, size, digest)
                path.chmod(0o400)
                if required:
                    try:
                        scan = scan_verified_upload(path, expected_digest=digest, maximum_bytes=size,
                                                    scan=store.malware_scanner.scan)
                        if scan.state != "clean":
                            return _report(digest, occurrence, "scan_unverified")
                    except (OSError, ValueError, AttributeError, RuntimeError):
                        return _report(digest, occurrence, "scan_unverified")
                with path.open("rb") as original:
                    if not _signature(suffix, original.read(1024)):
                        return _report(digest, occurrence, "unsupported_or_mismatched_type")
                report = _report(digest, occurrence)
                try:
                    report["tracks"] = recording_review(suffix, path, report["findings"], report["gaps"])
                except (ArithmeticError, IndexError, KeyError, OSError, TypeError, ValueError, struct.error):
                    report["gaps"].append("recording_inspection_incomplete")
                return _finish(report)
    except UploadProblem:
        return _report(digest, occurrence, "inspection_capacity_unavailable")


def _document_report(store, doc, selected=None):
    doc_id, version, digest = doc.document_id, doc.version_id, doc.digest
    occurrence = hashlib.sha256(f"{doc_id}:{version}:{digest}".encode()).hexdigest()
    identity = dict(document_id=doc_id, source_version_id=version)

    def unavailable(issue):
        return {**_report(digest, occurrence, issue), **identity}

    if doc.origin != "upload" or not digest:
        return unavailable("stored_original_required")
    name, size = doc.display_name, doc.size
    suffix = Path(name).suffix.casefold()
    media = suffix in DEMUX and doc.media_type == MEDIA_TYPES.get(suffix)
    if size > (MAX_MEDIA_FILE_BYTES if media else MAX_INSPECT_BYTES):
        return unavailable("inspection_size_limit")
    try:
        with store.mutation_guard():
            if store.get(doc_id) is not doc:
                return unavailable("original_changed")
            source = store.source_path(doc_id, verify_digest=True)
            required = store._scan_required(suffix)
            if not media:
                raw = store._read_regular_file(source, MAX_INSPECT_BYTES)
                if hashlib.sha256(raw).hexdigest() != digest:
                    return unavailable("original_changed")
        if media:
            report = _stored_recording(store, source, size, digest, suffix, required, occurrence)
        else:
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

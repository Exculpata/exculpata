"""Reconstruct unanchored proof excerpts from admitted original bytes without a workspace."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from .docx_extract import extract_docx_sections, extract_pptx_sections
from .extended_extract import extract_delimited, extract_email, extract_email_attachments, extract_xlsx
from .managed_storage import DEFAULT_DOCUMENT_FILE_BYTES
from .mobile_extract import mobile_sections
from .upload_contracts import DOCUMENT_MEDIA_TYPES, DOCX_MEDIA_TYPE, MOBILE_MEDIA_TYPES, PPTX_MEDIA_TYPE
from .pilot_uploads import PilotStore
from .pilot_records import PilotUnit
from .retrieval_candidates import Candidate
from .native_pdf import extract_pdf_pages
from .source_admission import is_stored_load_file


@contextmanager
def _verified_copy(row: dict, original: Path | bytes) -> Iterator[Path]:
    """Prove that the parser receives the bytes that were hashed, including for path inputs."""
    size = original.lstat().st_size if isinstance(original, Path) else len(original)
    if size > DEFAULT_DOCUMENT_FILE_BYTES:
        raise ValueError("Native proof replay exceeds the managed document limit.")
    with TemporaryDirectory(prefix="ci-proof-replay-") as scratch:
        path = Path(scratch) / "original"
        if isinstance(original, Path):
            PilotStore._copy_resumable_source(original, path, size, row["original_sha256"])
        elif isinstance(original, bytes) and hashlib.sha256(original).hexdigest() == row["original_sha256"]:
            path.write_bytes(original)
        else:
            raise ValueError("Proof source bytes changed.")
        yield path


def _native(row: dict, path: Path) -> tuple[list[PilotUnit], int]:
    kind, name = row["media_type"], row["source_name"]
    if DOCUMENT_MEDIA_TYPES.get(Path(name).suffix.casefold()) != kind:
        raise ValueError("Document format cannot be replayed.")
    if kind == "text/plain":
        if row["units"] == row["page_count"] == 0 and is_stored_load_file("upload", kind, name):
            return [], 0
        return PilotStore.text_units(path)
    if kind == "application/pdf":
        pages = extract_pdf_pages(path)
        return [PilotUnit(p.page_number, p.text.strip()) for p in pages if p.text.strip()], len(pages)
    if kind == DOCX_MEDIA_TYPE:
        units = [PilotUnit(s.section_number, s.text) for s in extract_docx_sections(path)]
        return units, len(units)
    if kind == PPTX_MEDIA_TYPE:
        units = [PilotUnit(s.section_number, s.text, location_label=f"Slide {s.slide}") for s in extract_pptx_sections(path)]
        return units, len(units)
    if kind in MOBILE_MEDIA_TYPES.values():
        sections, _ = mobile_sections(path, Path(name).suffix.casefold())
    elif kind == "message/rfc822":
        sections = extract_email(path)
    elif kind in {"text/csv", "text/tab-separated-values"}:
        sections = extract_delimited(path, "," if kind == "text/csv" else "\t")
    elif kind == DOCUMENT_MEDIA_TYPES[".xlsx"]:
        sections = extract_xlsx(path)
    else:
        raise ValueError("Recognition-derived evidence requires a trusted proof root.")
    return [PilotUnit(s.number, s.text, location_label=s.label) for s in sections], len(sections)


def _checked_native(row: dict, path: Path) -> list[PilotUnit]:
    units, pages = _native(row, path)
    expected_count = pages if row["media_type"] == "application/pdf" else len(units)
    if (type(row["page_count"]) is not int or type(row["units"]) is not int
            or pages != row["page_count"] or row["units"] != expected_count):
        raise ValueError("Proof population differs from the original.")
    return units


def iter_native_units(row: dict, original: Path | bytes) -> Iterator[tuple[int, str]]:
    """Yield primary native text only. Image-only PDF pages have no native unit."""
    with _verified_copy(row, original) as path:
        units = _checked_native(row, path)
    for unit in units:
        yield unit.number, unit.text


def _expected(row: dict, path: Path, attachments: bool):
    for ordinal, unit in enumerate(_checked_native(row, path), 1):
        candidate = Candidate(
            "", row["document_id"], f"chunk-{ordinal}", row["source_name"], unit.number, unit.text,
            line_start=unit.line_start, line_end=unit.line_end, location_label=unit.location_label or None,
        )
        yield candidate, candidate.citation
    if attachments and row["media_type"] == "message/rfc822":
        from .workbench_assistant_search import _attachment_candidate

        doc = SimpleNamespace(document_id=row["document_id"], display_name=row["source_name"],
                              version_id=row["source_version_id"])
        for attachment in extract_email_attachments(path).attachments:
            for index, section in enumerate(attachment.sections, 1):
                candidate, _ = _attachment_candidate(SimpleNamespace(matter_id=""), doc, attachment, index, section)
                yield candidate, candidate.location_label


def _matches_geometry(span: dict, media_type: str, raw: bytes) -> bool:
    if "bbox" not in span and "bbox_basis" not in span:
        return True
    if media_type != "application/pdf" or span.get("bbox_basis") != "pdf":
        return False
    from .visual_evidence import measure_native_pdf_bbox

    measured = measure_native_pdf_bbox(raw, span["unit_number"], span["excerpt"])
    return measured is not None and span["bbox"] == [str(coord) for coord in measured]


def _matches(row: dict, original: Path | bytes, requested: list[dict]) -> bool:
    wanted = {s["chunk_id"]: s for s in requested}
    if len(wanted) != len(requested):
        return False
    with _verified_copy(row, original) as path:
        raw = b""
        if row["media_type"] == "application/pdf" and any("bbox" in s for s in requested):
            from .visual_evidence import MAX_PDF_SOURCE_BYTES

            raw = PilotStore._read_regular_file(path, MAX_PDF_SOURCE_BYTES)
        attachments = any(key.startswith("attachment-") for key in wanted)
        for candidate, location in _expected(row, path, attachments):
            s = wanted.pop(candidate.chunk_id, None)
            if s is None:
                continue
            if (s["evidence_kind"] != "document" or s["excerpt"] != candidate.text
                    or s["location"] != location or type(s["unit_number"]) is not int
                    or s["unit_number"] != candidate.page_number
                    or type(s["line_start"]) is not type(candidate.line_start)
                    or type(s["line_end"]) is not type(candidate.line_end)
                    or s["line_start"] != candidate.line_start or s["line_end"] != candidate.line_end
                    or not _matches_geometry(s, row["media_type"], raw)):
                return False
    return not wanted


def verify_extracted_spans(inventory: list[dict], spans: list[dict],
                           originals: Mapping[str, Path | bytes], *, anchored: bool) -> bool:
    """Supplement the original, span and root hashes checked by verify_proof_bundle.

    A trusted root pins the previously resolved extraction, including OCR and
    transcript versions. Without that anchor, only exact native reconstructions
    are admissible. Never run OCR, recognition or visual inference during replay.
    """
    if anchored is True:
        return True
    try:
        rows = {row["document_id"]: row for row in inventory}
        selected = defaultdict(list)
        for span in spans:
            selected[span["document_id"]].append(span)
        return all(_matches(rows[doc], originals[doc], group) for doc, group in selected.items())
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError, RecursionError):
        return False

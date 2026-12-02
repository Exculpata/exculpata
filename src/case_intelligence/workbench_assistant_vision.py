"""Digest-verified, scope-enforced page/image inspection tool for CaseAssistant."""
from __future__ import annotations

import base64
import hashlib
import io
from pathlib import Path
from typing import Mapping

from .case_assistant_tools import AssistantAccessError, AssistantToolError
from .review_bench_v2 import Candidate

MAX_PAGE_IMAGE_BYTES = 2 * 1024 * 1024
_SUPPORTED_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
MACHINE_DERIVED_IMAGE_NOTICE = (
    "Visual inspection output is machine-derived from a digest-verified original page; "
    "attorney verification against the original exhibit is required."
)


def _render_pdf_page_png(source_path: Path, page: int) -> tuple[bytes | None, str]:
    """Render one 1-indexed PDF page to bounded PNG bytes if pypdfium2 is installed."""
    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]
    except ImportError:
        return None, "PDF page rendering requires pypdfium2 in this environment."
    pdf = pdfium.PdfDocument(str(source_path))
    try:
        total_pages = len(pdf)
        if page < 1 or page > total_pages:
            return None, f"Requested page {page} is out of range (1..{total_pages})."
        pdf_page = pdf[page - 1]
        try:
            bitmap = pdf_page.render(scale=1.5)
            pil_image = bitmap.to_pil()
            buf = io.BytesIO()
            pil_image.save(buf, format="PNG")
            data = buf.getvalue()
        finally:
            pdf_page.close()
    finally:
        pdf.close()
    if len(data) > MAX_PAGE_IMAGE_BYTES:
        return None, "Rendered PDF page exceeds the 2 MiB image inspection budget."
    return data, ""


def inspect_page_image(
    backend,
    matter_id: str,
    *,
    document_id: str,
    page: int = 1,
    focus: str = "",
    document_ids: frozenset[str] | None = None,
) -> Mapping[str, object]:
    """Verify original digest and return bounded image payload + SourceRef for visual inspection."""
    doc_id = str(document_id or "").strip()
    if not doc_id:
        raise AssistantToolError("inspect_page_image requires 'document_id'.")
    if document_ids is not None and doc_id not in document_ids:
        raise AssistantAccessError("Requested document is outside the authorized document scope.")
    matter = backend.bench._matter_by_id(matter_id)
    store = backend.bench.source_store(matter)
    doc = store.documents.get(doc_id)
    if doc is None:
        raise AssistantToolError(f"Unknown document_id '{doc_id}'.")
    store_root = Path(store.root).resolve()
    try:
        source_path = Path(store.source_path(doc_id, verify_digest=True)).resolve()
    except (KeyError, OSError, ValueError) as exc:
        return {
            "available": False,
            "document_id": doc_id,
            "source_name": doc.display_name,
            "location": f"Page {page}",
            "reason": f"Original digest verification failed: {exc}",
            "machine_derived_notice": MACHINE_DERIVED_IMAGE_NOTICE,
            "source_refs": [],
        }
    if not source_path.is_file() or not source_path.is_relative_to(store_root):
        return {
            "available": False,
            "document_id": doc_id,
            "source_name": doc.display_name,
            "location": f"Page {page}",
            "reason": "Original source file is missing or outside managed storage.",
            "machine_derived_notice": MACHINE_DERIVED_IMAGE_NOTICE,
            "source_refs": [],
        }
    media_type = str(getattr(doc, "media_type", "") or "").strip().casefold()
    out_bytes: bytes | None = None
    out_media = media_type
    location = f"Page {page}" if media_type == "application/pdf" else "Image"
    error_reason = ""
    if media_type in _SUPPORTED_IMAGE_TYPES:
        raw = source_path.read_bytes()
        if len(raw) > MAX_PAGE_IMAGE_BYTES:
            error_reason = "Original image exceeds the 2 MiB visual inspection cap."
        else:
            out_bytes = raw
    elif media_type == "application/pdf":
        out_bytes, error_reason = _render_pdf_page_png(source_path, page)
        out_media = "image/png"
    else:
        error_reason = f"Unsupported media type '{media_type or 'unknown'}' for visual inspection."

    if out_bytes is None:
        return {
            "available": False,
            "document_id": doc_id,
            "source_name": doc.display_name,
            "location": location,
            "media_type": media_type,
            "reason": error_reason,
            "machine_derived_notice": MACHINE_DERIVED_IMAGE_NOTICE,
            "source_refs": [],
        }

    img_sha256 = hashlib.sha256(out_bytes).hexdigest()
    units = list(doc.iter_parsed_units()) if doc.state == "ready" else []
    matched_unit = next(((idx, u) for idx, u in enumerate(units, 1) if getattr(u, "number", idx) == page), None)
    if matched_unit is not None:
        wc = backend._unit_citation(matter, store, doc, matched_unit[0], matched_unit[1])
    else:
        candidate = Candidate(
            matter_id=matter.matter_id,
            document_id=doc_id,
            chunk_id=f"img-p{page}",
            source_name=doc.display_name,
            page_number=page,
            text=f"[Visual inspection of {doc.display_name} ({location})]",
            score=1.0,
            line_start=None,
            line_end=None,
            source_version_id=str(getattr(doc, "version_id", "") or ""),
            excerpt_digest=img_sha256,
            location_label=location,
        )
        wc = backend.bench._citation(matter, candidate, store=store)
    backend._remember_citation(wc)
    ref = {
        "document_id": wc.document_id,
        "source_name": wc.source_name,
        "location": wc.location,
        "source_version_id": wc.source_version_id,
        "excerpt_digest": wc.excerpt_digest or img_sha256,
    }
    return {
        "available": True,
        "document_id": doc_id,
        "source_name": doc.display_name,
        "location": wc.location,
        "media_type": out_media,
        "bytes": len(out_bytes),
        "image_sha256": img_sha256,
        "focus": str(focus or "").strip()[:400],
        "machine_derived_notice": MACHINE_DERIVED_IMAGE_NOTICE,
        "image_base64": base64.b64encode(out_bytes).decode("ascii"),
        "source_refs": [ref],
    }

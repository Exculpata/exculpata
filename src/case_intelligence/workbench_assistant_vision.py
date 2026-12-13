"""Digest-verified, scope-enforced page/image inspection tool for CaseAssistant."""
from __future__ import annotations

import base64
from dataclasses import replace
import hashlib
import io
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Mapping

from .case_assistant_tools import AssistantAccessError, AssistantToolError
from .local_tools import resolve_binary, safe_subprocess_env
from .modules.discovery_review.tiff_preview import (
    MAX_TIFF_BYTES,
    TiffPreviewError,
    render_tiff_frame_bytes,
)
from .pilot_uploads import PilotUnit
from .retrieval_candidates import Candidate

MAX_PAGE_IMAGE_BYTES = 2 * 1024 * 1024
MAX_PHOTO_INSPECT_BYTES = 16 * 1024 * 1024
MAX_PDF_SOURCE_BYTES = 50 * 1024 * 1024
_PDF_RENDER_TIMEOUT_SECONDS = 30
_MAX_VISUAL_SUPPORT_PAGES = 2000
_SUPPORTED_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp", "image/tiff"})
_VISUAL_MEDIA_TYPES = _SUPPORTED_IMAGE_TYPES | frozenset({"application/pdf"})
MACHINE_DERIVED_IMAGE_NOTICE = (
    "Visual inspection output is machine-derived from a digest-verified original page; "
    "attorney verification against the original exhibit is required."
)


def _visual_location(doc, page: int) -> str:
    media_type = str(getattr(doc, "media_type", "") or "").strip().casefold()
    if media_type == "application/pdf":
        return f"Page {page}"
    if media_type == "image/tiff" and (page > 1 or int(getattr(doc, "page_count", 0) or 1) > 1):
        return f"Page {page}"
    return "Image"


def _visual_candidate(matter, doc, page: int) -> Candidate:
    location = _visual_location(doc, page)
    return Candidate(
        matter_id=matter.matter_id,
        document_id=doc.document_id,
        chunk_id=f"img-p{page}",
        source_name=doc.display_name,
        page_number=page,
        text=f"[Visual inspection of {doc.display_name} ({location})]",
        score=1.0,
        line_start=None,
        line_end=None,
        source_version_id=str(getattr(doc, "version_id", "") or ""),
        excerpt_digest=str(getattr(doc, "digest", "") or ""),
        location_label=location,
    )


def current_visual_workflow_citation(bench, matter, document, citation, store):
    """Re-resolve an image-backed img-pN citation against the current admitted version."""
    media_type = str(getattr(document, "media_type", "") or "").strip().casefold()
    if media_type not in _VISUAL_MEDIA_TYPES:
        return None
    if document.version_id != citation.source_version_id:
        return None
    if citation.unit_number < 1 or citation.chunk_id != f"img-p{citation.unit_number}":
        return None
    candidate = _visual_candidate(matter, document, citation.unit_number)
    current = bench._citation(matter, candidate, store)
    if (
        citation.support_token in bench._support_tokens(candidate)
        and current.chunk_id == citation.chunk_id
        and current.excerpt_digest == citation.excerpt_digest
        and current.evidence_kind == citation.evidence_kind
    ):
        return replace(
            current,
            support_token=citation.support_token,
            href=f"/matters/{matter.slug}?support={citation.support_token}#support-pane",
        )
    return None


def find_visual_support(bench, matter, store, token: str):
    """Resolve an image-backed support token for SupportView without weakening integrity."""
    documents = store.documents.values() if hasattr(store, "documents") else store.ready_documents()
    for document in documents:
        media_type = str(getattr(document, "media_type", "") or "").strip().casefold()
        if media_type not in _VISUAL_MEDIA_TYPES:
            continue
        if media_type in {"application/pdf", "image/tiff"}:
            page_limit = min(max(int(getattr(document, "page_count", 0) or 1), 1), _MAX_VISUAL_SUPPORT_PAGES)
            pages = range(1, page_limit + 1)
        else:
            pages = (1,)
        for page in pages:
            candidate = _visual_candidate(matter, document, page)
            if token in bench._support_tokens(candidate):
                unit = PilotUnit(
                    number=page,
                    text=candidate.text,
                    excerpt_digest=candidate.excerpt_digest,
                    location_label=candidate.location_label,
                )
                return document, (unit,), 0
    raise KeyError(token)


def _read_bounded_verified_bytes(path: Path, expected_digest: str, max_bytes: int) -> tuple[bytes | None, str]:
    with path.open("rb") as handle:
        raw = handle.read(max_bytes + 1)
    if len(raw) > max_bytes:
        return None, f"Original file exceeds the {max_bytes // (1024 * 1024)} MiB visual inspection cap."
    if expected_digest and hashlib.sha256(raw).hexdigest() != expected_digest:
        return None, "Original source bytes changed during inspection; digest mismatch."
    return raw, ""


def _load_verified_original_bytes(bench, store, doc, *, max_bytes: int) -> tuple[bytes | None, str]:
    """Read a bounded, post-read digest-verified snapshot for uploaded or registered originals."""
    expected_digest = str(getattr(doc, "digest", "") or "")
    if getattr(doc, "origin", "") == "registered":
        from .source_locations import SourceScanItem

        item = SourceScanItem(
            doc.relative_path,
            Path(doc.relative_path).name,
            doc.media_type,
            doc.size,
            doc.stable_device,
            doc.stable_inode,
            doc.stable_mtime_ns,
        )
        try:
            with tempfile.TemporaryDirectory(prefix="ci-vision-stage-") as tmp_dir:
                staged = bench.source_registry.stage(doc.source_location_id, item, Path(tmp_dir))
                if expected_digest and staged.sha256 != expected_digest:
                    return None, "Registered original changed on disk."
                # The current registry returns StagedSource.path. Older adapters
                # expose staged_path. Recheck the actual bounded bytes for both.
                path = getattr(staged, "path", None) or staged.staged_path
                return _read_bounded_verified_bytes(Path(path), expected_digest, max_bytes)
        except Exception as exc:
            return None, f"Registered original verification failed: {exc}"

    store_root = Path(store.root).resolve()
    try:
        source_path = Path(store.source_path(doc.document_id, verify_digest=True)).resolve()
    except (KeyError, OSError, ValueError) as exc:
        return None, f"Original digest verification failed: {exc}"
    if not source_path.is_file() or not source_path.is_relative_to(store_root):
        return None, "Original source file is missing or outside managed storage."
    try:
        return _read_bounded_verified_bytes(source_path, expected_digest, max_bytes)
    except OSError as exc:
        return None, f"Failed to read original source file: {exc}"


def _downscale_image_to_budget(raw_bytes: bytes, *, media_type: str) -> tuple[bytes | None, str, str]:
    """Shrink >2 MiB raster images safely into the assistant inspection budget."""
    if len(raw_bytes) <= MAX_PAGE_IMAGE_BYTES:
        return raw_bytes, media_type, ""
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError:
        return None, media_type, "Image exceeds the 2 MiB inspection budget and Pillow downscaling is unavailable."
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            transposed = ImageOps.exif_transpose(img)
            if transposed.mode not in {"RGB", "RGBA", "L", "LA"}:
                transposed = transposed.convert("RGBA" if "A" in transposed.getbands() else "RGB")
            for max_edge in (1600, 1280, 960, 720):
                working = transposed.copy()
                if max(working.size) > max_edge:
                    working.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
                if media_type == "image/jpeg":
                    out = io.BytesIO()
                    working.convert("RGB").save(out, format="JPEG", quality=85, optimize=True)
                    payload = out.getvalue()
                    if len(payload) <= MAX_PAGE_IMAGE_BYTES:
                        return payload, "image/jpeg", ""
                out_png = io.BytesIO()
                working.save(out_png, format="PNG", optimize=True)
                payload_png = out_png.getvalue()
                if len(payload_png) <= MAX_PAGE_IMAGE_BYTES:
                    return payload_png, "image/png", ""
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        return None, media_type, f"Image downscaling failed: {exc}"
    return None, media_type, "Image still exceeds the 2 MiB inspection budget after downscaling."


def _render_pdf_page_png_from_bytes(pdf_bytes: bytes, page: int) -> tuple[bytes | None, str]:
    """Render one 1-indexed PDF page from verified bytes using pdftoppm (or pypdfium2 fallback)."""
    if page < 1:
        return None, f"Requested page {page} is invalid (must be >= 1)."
    pdftoppm_bin = shutil.which("pdftoppm") or resolve_binary("pdftoppm") or ""
    if pdftoppm_bin:
        try:
            with tempfile.TemporaryDirectory(prefix="ci-vision-pdf-") as tmp_dir:
                tmp_root = Path(tmp_dir)
                tmp_pdf = (tmp_root / "source").with_suffix(".pdf")
                out_prefix = tmp_root / "page"
                tmp_pdf.write_bytes(pdf_bytes)
                proc = subprocess.run(
                    [
                        pdftoppm_bin,
                        "-png",
                        "-f",
                        str(page),
                        "-l",
                        str(page),
                        "-scale-to",
                        "1800",
                        "-singlefile",
                        str(tmp_pdf),
                        str(out_prefix),
                    ],
                    capture_output=True,
                    check=False,
                    timeout=_PDF_RENDER_TIMEOUT_SECONDS,
                    env=safe_subprocess_env(),
                )
                out_png = out_prefix.with_suffix(".png")
                if proc.returncode != 0 or not out_png.is_file():
                    return None, f"Requested page {page} could not be rendered from PDF."
                with out_png.open("rb") as handle:
                    data = handle.read(MAX_PAGE_IMAGE_BYTES * 4 + 1)
        except subprocess.TimeoutExpired:
            return None, "PDF page rendering timed out."
        except OSError as exc:
            return None, f"PDF page rendering failed: {exc}"
        downscaled, _out_type, err = _downscale_image_to_budget(data, media_type="image/png")
        if downscaled is None:
            return None, err or "Rendered PDF page exceeds the 2 MiB image inspection budget."
        return downscaled, ""

    try:
        import pypdfium2 as pdfium  # type: ignore[import-not-found]
    except ImportError:
        return None, "PDF page rendering requires poppler-utils (pdftoppm) or pypdfium2 in this environment."
    pdf = pdfium.PdfDocument(pdf_bytes)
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
    downscaled, _out_type, err = _downscale_image_to_budget(data, media_type="image/png")
    if downscaled is None:
        return None, err or "Rendered PDF page exceeds the 2 MiB image inspection budget."
    return downscaled, ""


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

    media_type = str(getattr(doc, "media_type", "") or "").strip().casefold()
    location = _visual_location(doc, page)
    if media_type not in _VISUAL_MEDIA_TYPES:
        return {
            "available": False,
            "document_id": doc_id,
            "source_name": doc.display_name,
            "location": location,
            "media_type": media_type,
            "reason": f"Unsupported media type '{media_type or 'unknown'}' for visual inspection.",
            "machine_derived_notice": MACHINE_DERIVED_IMAGE_NOTICE,
            "source_refs": [],
        }

    if media_type == "application/pdf":
        max_read = MAX_PDF_SOURCE_BYTES
    elif media_type == "image/tiff":
        max_read = MAX_TIFF_BYTES
    else:
        max_read = MAX_PHOTO_INSPECT_BYTES
    raw_bytes, error_reason = _load_verified_original_bytes(backend.bench, store, doc, max_bytes=max_read)
    out_bytes: bytes | None = None
    out_media = media_type
    if raw_bytes is not None:
        if media_type == "image/tiff":
            try:
                tiff_png, _frame_count = render_tiff_frame_bytes(raw_bytes, frame=page)
            except TiffPreviewError as exc:
                error_reason = str(exc)
            else:
                out_bytes, out_media, error_reason = _downscale_image_to_budget(tiff_png, media_type="image/png")
        elif media_type in _SUPPORTED_IMAGE_TYPES:
            out_bytes, out_media, error_reason = _downscale_image_to_budget(raw_bytes, media_type=media_type)
        else:
            out_bytes, error_reason = _render_pdf_page_png_from_bytes(raw_bytes, page)
            out_media = "image/png"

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
        candidate = _visual_candidate(matter, doc, page)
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

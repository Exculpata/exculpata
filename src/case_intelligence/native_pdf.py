"""Receive and check native page text and image coverage from an isolated PDF helper."""
from __future__ import annotations

from .pdf_extract_helper import HELPER_STARTUP_ERROR
import math
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PdfPage:
    page_number: int
    text: str
    image_coverage: float = 0.0
    image_evidence_known: bool = False


def extract_pdf_pages(path: Path) -> tuple[PdfPage, ...]:
    """Extract PDF text in a resource-limited, short-lived child process."""
    source = Path(path)
    if not source.is_file() or source.is_symlink():
        raise ValueError("PDF source must be a regular, non-symlink file")
    try:
        completed = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("pdf_extract_helper.py")),
                str(source),
            ],
            capture_output=True,
            check=False,
            timeout=15,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("PDF extraction timed out") from exc
    if len(completed.stdout) > 16 * 1024 * 1024:
        raise ValueError("PDF extraction output exceeded its limit")
    try:
        payload = json.loads(completed.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        if completed.returncode != 0:
            raise ValueError("PDF extraction could not start.") from exc
        raise ValueError("PDF could not be extracted") from exc
    if not isinstance(payload, dict):
        raise ValueError("PDF extraction returned invalid output")
    error = payload.get("error")
    if error == "encrypted":
        raise ValueError("Encrypted PDFs are not accepted in this pilot.")
    if error in {"page_limit", "page_text_limit", "total_text_limit", "chunk_limit"}:
        raise ValueError("That PDF exceeds the pilot extraction limits.")
    if error == HELPER_STARTUP_ERROR or (completed.returncode != 0 and not error):
        raise ValueError("PDF extraction could not start.")
    if completed.returncode != 0 or error:
        raise ValueError("That PDF is damaged or malformed.")
    pages = payload.get("pages")
    if not isinstance(pages, list) or len(pages) > 500:
        raise ValueError("PDF extraction returned invalid output")
    result: list[PdfPage] = []
    total = 0
    for index, item in enumerate(pages, 1):
        if (not isinstance(item, dict) or type(item.get("page_number")) is not int
                or item["page_number"] != index or not isinstance(item.get("text"), str)):
            raise ValueError("PDF extraction returned invalid output")
        image_coverage = item.get("image_coverage")
        image_evidence_known = item.get("image_evidence_known")
        if (type(image_coverage) not in (int, float) or not 0 <= image_coverage <= 1
                or not math.isfinite(image_coverage) or type(image_evidence_known) is not bool):
            raise ValueError("PDF extraction returned invalid image evidence")
        text = item["text"]
        if len(text) > 250_000:
            raise ValueError("That PDF exceeds the pilot extraction limits.")
        total += len(text)
        if total > 5_000_000:
            raise ValueError("That PDF exceeds the pilot extraction limits.")
        result.append(PdfPage(index, text, float(image_coverage), image_evidence_known))
    return tuple(result)

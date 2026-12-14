"""Private, byte-bounded preview and machine recognition of individual TIFF frames."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from .forensic_process_helper import decode
from .local_tools import safe_subprocess_env
from .tiff_codec import (
    HEADER, MAX_BATCH_BYTES, MAX_IMAGE_FRAMES, MAX_PREVIEW_EDGE, MAX_PREVIEW_PNG_BYTES,
    MAX_TIFF_BYTES, MAX_TIFF_PIXELS, TiffPreviewError,
)


class MissingFrame(TiffPreviewError):
    """A valid request is beyond the last frame."""


def frames(raw, frame, *, maximum=MAX_IMAGE_FRAMES, pixels=MAX_TIFF_PIXELS,
           edge=MAX_PREVIEW_EDGE, size=MAX_PREVIEW_PNG_BYTES):
    """Validate the whole frame chain before releasing even one preview."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_TIFF_BYTES:
        raise TiffPreviewError("The stored TIFF exceeds the preview byte limit.")
    helper = Path(__file__).with_name("tiff_codec.py")
    args = [sys.executable, "-I", str(helper), *map(str, (frame, maximum, pixels, edge, size))]
    with tempfile.TemporaryFile() as output:
        try:
            completed = subprocess.run(args, input=raw, stdout=output, stderr=subprocess.DEVNULL,
                                       env=safe_subprocess_env(), timeout=35)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TiffPreviewError("The TIFF decoder did not complete.") from exc
        if completed.returncode == 3:
            raise TiffPreviewError("The TIFF frame count exceeds the preview limit.")
        if completed.returncode == 4:
            raise MissingFrame("The requested TIFF frame is outside the image.")
        if completed.returncode or not HEADER.size <= output.tell() <= MAX_BATCH_BYTES:
            raise TiffPreviewError("The TIFF frame chain could not be read safely.")
        output.seek(0)
        count = None
        for n in range(1, maximum + 1):
            header = output.read(HEADER.size)
            if len(header) != HEADER.size:
                raise TiffPreviewError("Truncated frame header.")
            total, width, height, length = HEADER.unpack(header)
            if (count not in (None, total) or not 1 <= total <= maximum
                    or not 0 < width * height <= pixels or not 0 <= length <= size
                    or bool(frame) != bool(length)):
                raise TiffPreviewError("Invalid frame header.")
            count = total
            png = output.read(length)
            if len(png) != length or png and not png.startswith(b"\x89PNG\r\n\x1a\n"):
                raise TiffPreviewError("Invalid preview.")
            yield total, width, height, png
            if frame != -1 or n == count:
                break
        if output.read(1):
            raise TiffPreviewError("Unexpected frame data.")


def read_pages(raw):
    language = os.getenv("CASE_INTELLIGENCE_OCR_LANGUAGE", "eng").strip()
    if not re.fullmatch(r"[A-Za-z0-9_+-]{1,40}", language):
        language = "eng"
    deadline = time.monotonic() + 120
    remaining = 5_000_000
    pages = []
    for number, (_, width, height, png) in enumerate(frames(raw, -1), 1):
        row = dict(page=number, width=width, height=height, preview_sha256=sha256(png).hexdigest(),
                   recognition="machine reading")
        pages.append(row)
        seconds = deadline - time.monotonic()
        if seconds < 1 or not remaining:
            row["gap"] = "ocr_budget"
            continue
        try:
            text = decode("tesseract", ["stdin", "stdout", "-l", language, "--psm", "6"], png,
                          limit=min(1_000_000, remaining * 4), timeout=min(15, seconds))
            value = text.decode().replace("\r\n", "\n").replace("\r", "\n").strip()
            if not value:
                row["gap"] = "no_recognized_text"
            elif len(value) > remaining:
                row["gap"] = "ocr_text_budget"
            else:
                remaining -= len(value)
                row["ocr"] = value
        except (OSError, ValueError):
            row["gap"] = "ocr_unavailable"
    return pages


def scan_review(raw, report):
    try:
        pages = read_pages(raw)
    except (OSError, TiffPreviewError):
        report["gaps"].append("tiff_frame_chain_or_preview_unavailable")
        return
    report["pages"] = pages
    report["coverage"] = dict(total_pages=len(pages), inspected_pages=len(pages),
                              recognized_pages=sum("ocr" in page for page in pages))
    for row in pages:
        row["sha256"] = report["sha256"]
        if "gap" in row:
            report["gaps"].append(f"page_{row['page']}_{row['gap']}")

"""Bounded PDF rasterization and local OCR with explicit coverage status."""
from __future__ import annotations

from case_intelligence.legacy_names import LEGACY_STEM
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from .local_tools import resolve_binary, safe_subprocess_env
from .upload_contracts import (
    MAX_PDF_PAGE_CHARS, MAX_OCR_RASTER_BYTES, OCR_TIMEOUT_SECONDS, OCR_LOW_WORD_CONFIDENCE,
    OCR_CONFIDENT_WORD, OCR_REORIENT_LOW_SHARE, OCR_REORIENT_DEGREES, MAX_OCR_TSV_BYTES,
)


@dataclass(frozen=True)
class PdfOcrResult:
    text: str = ""
    status: str = "failed"


class _OcrStop(Exception):
    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


@dataclass(frozen=True)
class _OcrReading:
    text: str
    words: tuple[tuple[str, float], ...]


def _rotate_pgm(raster: bytes, degrees: int) -> bytes | None:
    """Rotate binary 8-bit grayscale pixels clockwise; None if not that format."""
    header = re.match(rb"P5\s+(\d+)\s+(\d+)\s+255\s", raster)
    if header is None:
        return None
    width, height = (int(value) for value in header.groups())
    pixels = raster[header.end():]
    if not width or not height or len(pixels) != width * height:
        return None
    if degrees == 180:
        return raster[:header.end()] + pixels[::-1]
    if degrees == 90:
        rotated = b"".join(pixels[(height - 1) * width + column::-width] for column in range(width))
    else:
        rotated = b"".join(pixels[width - 1 - column::width] for column in range(width))
    return b"P5\n%d %d\n255\n" % (height, width) + rotated


def _tesseract_reading(
    raster: bytes, language: str, mode: str, timeout: float, environment: dict[str, str],
) -> _OcrReading:
    """Return text and word confidences from one bounded Tesseract run."""
    import sys

    with tempfile.TemporaryDirectory(prefix=f"{LEGACY_STEM}-ocr-") as directory:
        base = Path(directory) / "page"
        recognized = subprocess.run(
            [
                sys.executable, "-I", "-S", str(Path(__file__).with_name("ocr_process_helper.py")),
                str(MAX_OCR_TSV_BYTES),
                resolve_binary("tesseract") or "/usr/bin/tesseract", "stdin", str(base), "-l", language,
                "--psm", mode, "txt", "tsv",
            ],
            input=raster,
            capture_output=True,
            check=False,
            timeout=timeout,
            env=environment,
            cwd=directory,
        )
        # The helper writes this short receipt before exec. Use the actual
        # inherited cap, not just the nominal maximum, and never trust output
        # from a process that did not report successful limit installation.
        receipt_line, separator, _ = recognized.stdout[:32].partition(b"\n")
        receipt = re.fullmatch((rf"{LEGACY_STEM}-ocr-limit:([0-9]{{1,8}})").encode(), receipt_line) if separator else None
        if receipt is None or (effective_limit := int(receipt[1])) > MAX_OCR_TSV_BYTES:
            raise _OcrStop("failed")
        text_path, table_path = base.with_suffix(".txt"), base.with_suffix(".tsv")
        # Without a confidence table the reading is kept but never re-oriented.
        table_size = table_path.stat().st_size if table_path.is_file() else 0
        text_size = text_path.stat().st_size if text_path.is_file() else 0
        # The child enforces RLIMIT_FSIZE before exec, so output cannot grow past
        # the cap while recognition runs. Treat a file reaching the cap as
        # incomplete even if the executable fails to report its write error.
        if (text_size >= effective_limit or table_size >= effective_limit
                or text_size > MAX_PDF_PAGE_CHARS):
            raise _OcrStop("output_limit")
        if recognized.returncode != 0:
            raise _OcrStop("failed")
        text = text_path.read_bytes().decode("utf-8", errors="strict").strip()
        table = table_path.read_bytes().decode("utf-8", errors="strict") if table_size else ""
    words = []
    for row in table.splitlines()[1:]:
        fields = row.split("\t")
        if len(fields) != 12 or fields[0] != "5" or not any(c.isalnum() for c in fields[11]):
            continue
        try:
            confidence = float(fields[10])
        except ValueError:
            continue
        if confidence >= 0:
            words.append((fields[11], confidence))
    return _OcrReading(text, tuple(words))


def _ocr_word_keys(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.casefold())


def _new_ocr_words(reading: _OcrReading, native_words: list[str]) -> list[tuple[str, float]]:
    """Discount complete native occurrences, including bounded joined runs."""
    from array import array

    words = [(key, confidence) for word, confidence in reading.words for key in _ocr_word_keys(word)]
    if not native_words or not words:
        return words
    ocr_keys = {key for key, _ in words}
    single_occurrences: dict[str, array] = {}
    joined_occurrences: dict[str, array] = {}
    # Index original positions once. Compact integer pairs bound index storage;
    # inverse joins are indexed only for keys actually present in OCR output.
    for start, word in enumerate(native_words):
        single_occurrences.setdefault(word, array("I")).extend((start, start + 1))
        joined = word
        for end in range(start + 1, min(len(native_words), start + 12)):
            if len(joined) + len(native_words[end]) > 256:
                break
            joined += native_words[end]
            if joined in ocr_keys:
                joined_occurrences.setdefault(joined, array("I")).extend((start, end + 1))
    consumed = bytearray(len(native_words))
    single_cursors: dict[str, int] = {}
    joined_cursors: dict[str, int] = {}

    def available(occurrences: dict[str, array], cursors: dict[str, int], key: str):
        spans = occurrences.get(key)
        if spans is None:
            return None
        cursor = cursors.get(key, 0)
        while cursor < len(spans):
            start, end = spans[cursor], spans[cursor + 1]
            if not any(consumed[start:end]):
                cursors[key] = cursor
                return start, end
            # A used occurrence cannot be reused through an overlapping join.
            cursor += 2
        cursors[key] = cursor
        return None

    added = []
    index = 0
    while index < len(words):
        joined = words[index][0]
        single = available(single_occurrences, single_cursors, joined)
        inverse = available(joined_occurrences, joined_cursors, joined)
        span = min((value for value in (single, inverse) if value is not None), default=None)
        match = (*span, index + 1) if span is not None else None
        # Missing native whitespace can join stamp words. Match an entire run,
        # never a substring, and bound work even for hostile confidence tables.
        for end in range(index + 1, min(len(words), index + 12)):
            if len(joined) + len(words[end][0]) > 256:
                break
            joined += words[end][0]
            span = available(single_occurrences, single_cursors, joined)
            if span is not None:
                match = (*span, end + 1)
        if match is not None:
            start, end, index = match
            consumed[start:end] = b"\x01" * (end - start)
        else:
            added.append(words[index])
            index += 1
    return added


def _confident_new_words(reading: _OcrReading, native_words: list[str]) -> int:
    return sum(confidence >= OCR_CONFIDENT_WORD for _, confidence in _new_ocr_words(reading, native_words))


def pdf_ocr_mode() -> str:
    configured = os.getenv("CASE_INTELLIGENCE_OCR_MODE", os.getenv("CASE_REVIEW_OCR_MODE", ""))
    mode = configured.strip().casefold()
    return mode if mode in {"expanded", "selective"} else "off"


def _ocr_pdf_page(source: Path, page_number: int, *, native_text: str = "") -> PdfOcrResult:
    """Recognize a bounded page, retaining the reason no text was obtained."""
    environment = safe_subprocess_env()
    try:
        rendered = subprocess.run(
            [
                resolve_binary("pdftoppm") or "/usr/bin/pdftoppm", "-f", str(page_number), "-l", str(page_number),
                "-scale-to", "2600", "-gray", "-singlefile", str(source),
            ],
            capture_output=True,
            check=False,
            timeout=OCR_TIMEOUT_SECONDS,
            env=environment,
        )
        if len(rendered.stdout) > MAX_OCR_RASTER_BYTES:
            return PdfOcrResult(status="output_limit")
        if rendered.returncode != 0 or not rendered.stdout:
            return PdfOcrResult(status="failed")
        language = os.getenv("CASE_INTELLIGENCE_OCR_LANGUAGE", "eng").strip()
        if not re.fullmatch(r"[A-Za-z0-9_+-]{1,40}", language):
            language = "eng"
        # Automatic orientation/layout first; block fallback is only for an empty
        # result. Length is not a quality score and never replaces native text.
        for page_segmentation_mode in ("1", "6"):
            reading = _tesseract_reading(
                rendered.stdout, language, page_segmentation_mode, OCR_TIMEOUT_SECONDS, environment,
            )
            if any(character.isalnum() for character in reading.text):
                break
        else:
            return PdfOcrResult(status="no_text")
    except _OcrStop as stop:
        return PdfOcrResult(status=stop.status)
    except subprocess.TimeoutExpired:
        return PdfOcrResult(status="timed_out")
    except (OSError, UnicodeDecodeError):
        return PdfOcrResult(status="failed")
    # Judge only what OCR adds: confident native stamp words must not mask a
    # misread body.
    native_words = _ocr_word_keys(native_text)
    added = [confidence for _, confidence in _new_ocr_words(reading, native_words)]
    low = sum(1 for confidence in added if confidence < OCR_LOW_WORD_CONFIDENCE)
    # A populated native-only table can mean an unread rotated image body.
    # Missing word confidences cannot support orientation comparison.
    if not reading.words or (added and low < OCR_REORIENT_LOW_SHARE * len(added)):
        return PdfOcrResult(text=reading.text, status="recognized")
    # Tesseract keeps the unrotated reading when its orientation estimate is
    # weak (sparse text, or an upright stamp over a turned scan). Retry the
    # other orientations within one extra timeout. A retry replaces the first
    # reading only with more confident words that native text lacks; competing
    # readings are never merged, and a failed retry keeps the best completed reading.
    selected, best = reading, _confident_new_words(reading, native_words)
    deadline = time.monotonic() + OCR_TIMEOUT_SECONDS
    for degrees in OCR_REORIENT_DEGREES:
        if time.monotonic() >= deadline:
            break
        rotated = _rotate_pgm(rendered.stdout, degrees)
        # Rotation consumes the shared budget; never launch after it expires.
        remaining = deadline - time.monotonic()
        if rotated is None or remaining <= 0:
            break
        try:
            candidate = _tesseract_reading(rotated, language, page_segmentation_mode, remaining, environment)
        except (_OcrStop, subprocess.TimeoutExpired, OSError, UnicodeDecodeError):
            break
        score = _confident_new_words(candidate, native_words)
        if score <= best or not any(character.isalnum() for character in candidate.text):
            continue
        selected, best = candidate, score
        # A confident fragment is not evidence of complete recognition. Evaluate
        # the remaining orientations while the shared deadline permits it.
    return PdfOcrResult(text=selected.text, status="recognized")


def _combine_pdf_text(native: str, recognized: str) -> str:
    """Keep native bytes of derived text; append distinct recognized lines."""
    if not native:
        return recognized.strip()

    def normalized(value: str) -> str:
        return " ".join(value.casefold().split())

    if normalized(native) == normalized(recognized):
        return native
    # Set membership keeps merging linear in bounded input size, including
    # OCR output containing many short lines. Do not scan the whole native
    # page once for every recognized line.
    existing = {normalized(line) for line in native.splitlines()}
    additions: list[str] = []
    for line in recognized.splitlines():
        line = line.strip()
        key = normalized(line)
        if not key or key in existing:
            continue
        additions.append(line)
        existing.add(key)
    return native + ("\n\n" + "\n".join(additions) if additions else "")

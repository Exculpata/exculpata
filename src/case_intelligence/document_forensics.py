"""Review leads from chronology and differences between rendered and native pages."""
from __future__ import annotations

from itertools import pairwise
from collections import Counter
from datetime import datetime
from email.utils import parsedate_to_datetime
import math
import struct
from xml.etree import ElementTree

from .forensic_process_helper import decode, pgm_pixels


_MAX_PAGES = 12
_MAX_WORDS = 20000
_MAX_PIXELS = 8_000_000


def _metadata(format_name, original, modified, findings, gaps):
    if not original or not modified:
        gaps.append(f"{format_name}_timestamps_incomplete")
        return
    if (original.tzinfo is None) != (modified.tzinfo is None):
        gaps.append(f"{format_name}_timestamp_zones_unresolved")
        return
    if modified < original:
        findings.append(dict(kind="metadata_reversal", format=format_name,
                             original=original.isoformat(), modified=modified.isoformat(),
                             clock="wall clock only" if original.tzinfo is None else "zoned"))


def email_hops(message, findings, gaps):
    times = []
    for hop in message.get_all("Received", []):
        try:
            stamp = parsedate_to_datetime(str(hop).rsplit(";", 1)[1].strip())
            if stamp.tzinfo is None:
                raise ValueError
            times.append(stamp)
        except (IndexError, ValueError, OverflowError, TypeError):
            gaps.append("mail_hop_clock_unresolved")
            times.append(None)
    for index, (later, earlier) in enumerate(pairwise(times), 1):
        if earlier and later and earlier > later:
            findings.append(dict(kind="hop_reversal", received_header=index,
                                 difference_seconds=int((earlier - later).total_seconds())))


def _exif(data):
    order = {b"II": "<", b"MM": ">"}.get(data[:2])
    if not order or struct.unpack_from(order + "H", data, 2)[0] != 42:
        raise ValueError("Invalid TIFF header")
    clocks = {}
    offset = struct.unpack_from(order + "I", data, 4)[0]
    for _ in range(2):
        child = None
        size = struct.unpack_from(order + "H", data, offset)[0]
        if size > 1024:
            raise ValueError("Oversized EXIF directory")
        for index in range(size):
            tag, kind, n, value = struct.unpack_from(order + "HHII", data, offset + 2 + index * 12)
            if tag == 34665 and kind == 4 and n == 1:
                child = value
            if tag not in (306, 36867):
                continue
            if tag in clocks or kind != 2 or n != 20 or data[value+19:value+20] != b"\x00":
                raise ValueError("Ambiguous EXIF clock")
            clocks[tag] = datetime.strptime(data[value:value + 19].decode("ascii"), "%Y:%m:%d %H:%M:%S")
        if not child:
            break
        offset = child
    return clocks


def image_review(raw: bytes, findings: list, gaps: list) -> None:
    if raw.startswith(b"\xff\xd8"):
        index = 2
        blocks = []
        while index < len(raw) and raw[index:index + 1] == b"\xff":
            marker = raw[index + 1]
            if marker in (0xDA, 0xD9):
                break
            size = int.from_bytes(raw[index + 2:index + 4], "big")
            if size < 2 or index + 2 + size > len(raw):
                raise ValueError("Invalid JPEG segment")
            if marker == 0xE1 and raw[index+4:index+10] == b"Exif\x00\x00":
                blocks.append(raw[index + 10:index + 2 + size])
            index += 2 + size
        if len(blocks) != 1:
            gaps.append("exif_missing_or_ambiguous")
            return
        raw = blocks[0]
    clocks = _exif(raw)
    _metadata("exif", clocks.get(36867), clocks.get(306), findings, gaps)


def _word_key(value: str) -> str:
    return "".join(c for c in value.casefold() if c.isalnum())


def _compare_page(raw: bytes, number: int, page, findings: list) -> None:
    raster = decode("pdftoppm", [
        "-f", str(number), "-l", str(number), "-gray", "-singlefile", "-scale-to", "1750", "-",
    ], raw, limit=4_000_000)
    width, height, pixels = pgm_pixels(raster)
    # Count missing words locally. Never repeat possibly concealed words in reports.
    rendered = decode("tesseract", ["stdin", "stdout", "--psm", "6"], raster, limit=1_000_000)
    recognized = Counter(_word_key(word) for word in rendered.decode().split())
    page_width, page_height = float(page.get("width")), float(page.get("height"))
    if not all(math.isfinite(value) and value > 0 for value in (page_width, page_height)):
        raise ValueError("Invalid page size")
    sx, sy = width / page_width, height / page_height
    missing = dark = blank = 0
    budget = _MAX_PIXELS
    bounds = None
    words = page.findall("word")
    if len(words) > _MAX_WORDS:
        raise ValueError("Too many text regions")
    for word in words:
        key = _word_key(word.text or "")
        if not key:
            continue
        if recognized[key]:
            recognized[key] -= 1
            continue
        missing += 1
        box = [float(word.get(name)) for name in ("xMin", "yMin", "xMax", "yMax")]
        x0, y0, x1, y1 = box
        if not (0 <= x0 < x1 <= page_width and 0 <= y0 < y1 <= page_height):
            raise ValueError("Invalid text region")
        left, right = max(0, math.floor(x0 * sx)), min(width, math.ceil(x1 * sx))
        top, bottom = max(0, math.floor(y0 * sy)), min(height, math.ceil(y1 * sy))
        if right <= left or bottom <= top:
            continue
        area = (right - left) * (bottom - top)
        budget -= area
        if budget < 0:
            raise ValueError("Text geometry budget reached")
        region = b"".join(pixels[y * width + left:y * width + right] for y in range(top, bottom))
        if region.count(b"\x00") >= area * 0.95:
            dark += 1
        elif region.count(b"\xff") >= area * 0.995:
            blank += 1
        else:
            continue
        if bounds is None:
            bounds = box
        else:
            bounds = [min(bounds[0], x0), min(bounds[1], y0), max(bounds[2], x1), max(bounds[3], y1)]
    if dark or blank:
        findings.append(dict(kind="obscured_text", page=number, bbox=bounds,
                             bbox_basis="page points from top left", dark_regions=dark,
                             blank_regions=blank, native_words=len(words), ocr_unmatched=missing))
    elif missing >= 4 and missing > len(words) * 0.7:
        findings.append(dict(kind="ocr_divergence", page=number, native_words=len(words), ocr_unmatched=missing))


def pdf_review(raw: bytes, findings: list, gaps: list, *, collect=None) -> None:
    # This XHTML is emitted by Poppler. Reject any internal entity declarations.
    result = decode("pdftotext", ["-bbox", "-l", str(_MAX_PAGES + 1), "-", "-"], raw, limit=4_000_000)
    if b"<!ENTITY" in result.upper():
        raise ValueError("Unsafe page inventory")
    try:
        root = ElementTree.fromstring(result)
    except ElementTree.ParseError as exc:
        raise ValueError("Incomplete page inventory") from exc
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    clocks = {}
    for meta in root.findall("head/meta"):
        key = meta.get("name")
        if key in ("CreationDate", "ModDate"):
            try:
                clocks[key] = datetime.fromisoformat(meta.get("content", ""))
            except ValueError:
                gaps.append("pdf_clock_unresolved")
    _metadata("pdf", clocks.get("CreationDate"), clocks.get("ModDate"), findings, gaps)
    pages = root.findall("body/doc/page")
    if not pages:
        raise ValueError("No readable pages")
    for number, page in enumerate(pages, 1):
        if number > _MAX_PAGES:
            gaps.append(f"pdf_page_budget_from_{number}")
            if collect:
                collect(number, None)
            break
        if page.find("word") is None:
            gaps.append(f"page_{number}_no_native_text")
            if collect:
                collect(number, None)
            continue
        readable = False
        try:
            start = len(findings)
            _compare_page(raw, number, page, findings)
            readable = start == len(findings)
        except (ValueError, TypeError, OSError, ArithmeticError):
            gaps.append(f"page_{number}_comparison_unavailable")
        if collect:
            collect(number, page if readable else None)

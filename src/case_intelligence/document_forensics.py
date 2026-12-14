"""Review leads from chronology and differences between rendered and native pages."""
from __future__ import annotations

from itertools import pairwise
from collections import Counter
from datetime import datetime
from email.utils import parsedate_to_datetime
import math
from pathlib import Path
import tempfile
import struct
import re
import time

from .archive_parts import bounded_xml

from .forensic_process_helper import decode, pgm_pixels


_MAX_PAGES = 500
_WINDOW = 12
_MAX_SECONDS = 420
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


class _PageImages:
    """Reuse the local renderer and recognizer for a bounded set of pages."""

    def __init__(self, raw, first, last):
        self.raw = raw
        self.first = first
        self.last = last
        self.frames = None

    def _batch(self):
        count = self.last - self.first + 1
        with tempfile.TemporaryDirectory(prefix="exculpata-pages-") as temp:
            root = Path(temp).resolve()
            if any(c in str(root) for c in "\r\n"):
                raise ValueError("Invalid staging root")
            # These names are generated entirely by Poppler inside a private
            # empty directory. No reference from the PDF becomes an input path.
            decode("pdftoppm", [
                "-f", str(self.first), "-l", str(self.last), "-gray", "-scale-to", "1750",
                "-", str(root / "page"),
            ], self.raw, limit=4_000_000)
            paths = {}
            for path in root.iterdir():
                match = re.fullmatch(r"page-([0-9]{1,9})\.pgm", path.name)
                if not match or path.is_symlink() or not path.is_file() or path.stat().st_size > 4_000_000:
                    raise ValueError("Unverified raster")
                number = int(match[1])
                if number in paths:
                    raise ValueError("Duplicate raster")
                paths[number] = path
            numbers = range(self.first, self.last + 1)
            if set(paths) != set(numbers):
                raise ValueError("Incomplete image sequence")
            listing = root / "pages-list"
            listing.write_text("".join(f"{paths[n]}\n" for n in numbers), encoding="utf-8")
            readings = decode("tesseract", [str(listing), "stdout", "--psm", "6"],
                              None, limit=count * 1_000_000).split(b"\f")
            if len(readings) != count or any(len(text) > 1_000_000 for text in readings):
                raise ValueError("Unverified recognition sequence")
            return {n: (paths[n].read_bytes(), text) for n, text in zip(numbers, readings, strict=True)}

    def read(self, number):
        if self.frames is None:
            self.frames = {}
            if self.first != self.last:
                try:
                    self.frames = self._batch()
                except (ValueError, OSError):
                    # Failing a batch does not certify or discard any page.
                    pass
        if number in self.frames:
            return self.frames.pop(number)
        raster = decode("pdftoppm", [
            "-f", str(number), "-l", str(number), "-gray", "-singlefile", "-scale-to", "1750", "-",
        ], self.raw, limit=4_000_000)
        return raster, decode("tesseract", ["stdin", "stdout", "--psm", "6"], raster, limit=1_000_000)


def _compare_page(raw, number: int, page, findings: list) -> None:
    images = _PageImages(raw, number, number) if isinstance(raw, bytes) else raw
    raster, rendered = images.read(number)
    width, height, pixels = pgm_pixels(raster)
    # Count missing words locally. Never repeat possibly concealed words in reports.
    recognized = Counter(_word_key(word) for word in rendered.decode().split())
    page_width, page_height = float(page.get("width")), float(page.get("height"))
    if not all(math.isfinite(value) and value > 0 for value in (page_width, page_height)):
        raise ValueError("Invalid page size")
    sx, sy = width / page_width, height / page_height
    missing = dark = blank = solid = 0
    budget = _MAX_PIXELS
    bounds = None
    words = page.findall("word")
    if len(words) > _MAX_WORDS:
        raise ValueError("Too many text regions")
    for word in words:
        key = _word_key(word.text or "")
        if not key:
            continue
        # A match elsewhere on the page cannot clear a covered occurrence.
        if recognized[key]:
            recognized[key] -= 1
        else:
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
        elif area >= 16 and region.count(region[0]) == area:
            solid += 1
        else:
            continue
        if bounds is None:
            bounds = box
        else:
            bounds = [min(bounds[0], x0), min(bounds[1], y0), max(bounds[2], x1), max(bounds[3], y1)]
    if dark or blank or solid:
        findings.append(dict(kind="obscured_text", page=number, bbox=bounds,
                             bbox_basis="page points from top left", dark_regions=dark,
                             blank_regions=blank, uniform_regions=solid, native_words=len(words), ocr_unmatched=missing))
    elif missing >= 4 and missing > len(words) * 0.7:
        findings.append(dict(kind="ocr_divergence", page=number, native_words=len(words), ocr_unmatched=missing))


def _window(raw, start, end):
    result = decode("pdftotext", ["-bbox", "-f", str(start), "-l", str(end), "-", "-"], raw, limit=4_000_000)
    # Poppler writes an XHTML declaration. Strip that fixed declaration only,
    # leaving any supplied document type or entity for the XML guard to reject.
    result = re.sub(rb'\A<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1\.0 Transitional//EN" '
                    rb'"http://www\.w3\.org/TR/xhtml1/DTD/xhtml1-transitional\.dtd">', b"", result, count=1)
    root = bounded_xml(result)
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    pages = root.findall("body/doc/page")
    if not pages or len(pages) > end - start + 1:
        raise ValueError("No reliable page inventory")
    return root, pages


def _pdf_clock(root, findings, gaps):
    clocks = {}
    for meta in root.findall("head/meta"):
        key = meta.get("name")
        if key in ("CreationDate", "ModDate"):
            try:
                clocks[key] = datetime.fromisoformat(meta.get("content", ""))
            except ValueError:
                gaps.append("pdf_clock_unresolved")
    _metadata("pdf", clocks.get("CreationDate"), clocks.get("ModDate"), findings, gaps)


def pdf_review(raw: bytes, findings: list, gaps: list, *, total=None, collect=None):
    """Window native boxes. Split an unreadable window down to individual pages."""
    deadline = time.monotonic() + _MAX_SECONDS
    maximum = min(total, _MAX_PAGES) if total is not None else _MAX_PAGES
    inspected = compared = last = 0
    unreadable = []
    clock_seen = False

    def read(first, end):
        nonlocal inspected, compared, last, clock_seen, total, maximum
        if time.monotonic() >= deadline:
            return False
        try:
            root, pages = _window(raw, first, end)
            if len(pages) != end - first + 1:
                if total is not None:
                    raise ValueError("Incomplete inventory")
                total = maximum = first + len(pages) - 1
        except (OSError, TypeError, ValueError, ArithmeticError):
            if first < end:
                middle = (first + end) // 2
                return read(first, middle) and middle < maximum and read(middle + 1, min(end, maximum))
            gaps.append(f"page_{first}_inventory_unavailable")
            unreadable.append(first)
            last = first
            if collect:
                collect(first, None)
            return total is not None
        if not clock_seen:
            _pdf_clock(root, findings, gaps)
            clock_seen = True
        for number, page in enumerate(pages, first):
            if (number - first) % 6 == 0:
                images = _PageImages(raw, number, min(first + len(pages) - 1, number + 5))
            if time.monotonic() >= deadline:
                return False
            readable = False
            last = number
            if page.find("word") is None:
                gaps.append(f"page_{number}_no_native_text")
                inspected += 1
            else:
                try:
                    start = len(findings)
                    _compare_page(images, number, page, findings)
                    inspected += 1
                    compared += 1
                    readable = start == len(findings)
                except (ValueError, TypeError, OSError, ArithmeticError):
                    unreadable.append(number)
                    gaps.append(f"page_{number}_comparison_unavailable")
            if collect:
                collect(number, page if readable else None)
        return True

    while last < maximum and read(last + 1, min(last + _WINDOW, maximum)):
        pass
    if total is None:
        gaps.append("pdf_total_pages_unknown")
    elif total < 1:
        gaps.append("pdf_no_readable_pages")
    if (last < maximum or total is None and last >= _MAX_PAGES
            or total is not None and last < total):
        gaps.append(f"pdf_page_budget_from_{last+1}")
        if collect:
            collect(last + 1, None)
    return dict(inspected_pages=inspected, compared_pages=compared, total_pages=total,
                unreadable_pages=unreadable, capped_pages=None if total is None else total - last,
                max_pages=_MAX_PAGES, time_budget_seconds=_MAX_SECONDS)

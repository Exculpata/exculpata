"""Physical row and page evidence shared by tabular discovery compilers."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from io import StringIO
import math
import re

from .extended_extract import MAX_CELLS, MAX_COLUMNS, MAX_EXTRACTED_CHARS, MAX_ROWS, column_index, xlsx_sheets


@dataclass(frozen=True, slots=True)
class Row:
    cells: tuple[str, ...]
    number: int
    page: int = 1
    sheet: str = ""
    box: tuple[float, ...] = ()
    issue: str = ""

    def locator(self, digest, *, page=None):
        result = dict(sha256=digest, page=page or self.page, row=self.number)
        if self.sheet:
            result["sheet"] = self.sheet
        if self.box:
            result.update(bbox=list(self.box), bbox_basis="page points from top left")
        return result


def _sheets(raw):
    for number, (label, rows) in enumerate(xlsx_sheets(raw), 1):
        if not rows:
            yield Row((), 1, number, label, issue="empty worksheet")
        for cells, physical in rows:
            values = {}
            for name, value in cells:
                column = column_index(name.rstrip("0123456789"))
                values[column] = value
            yield Row(tuple(values.get(i, "") for i in range(max(values, default=-1) + 1)),
                      physical, number, label)


def _delimited(suffix, raw):
    if len(raw) > 25 * 1024**2:
        raise ValueError("Delimited table exceeds inspection size")
    try:
        reader = csv.reader(StringIO(raw.decode("utf-8-sig"), newline=""),
                            delimiter="\t" if suffix == ".tsv" else ",", strict=True)
        for number, cells in enumerate(reader, 1):
            yield Row(tuple(value.strip() for value in cells), number)
    except csv.Error as exc:
        raise ValueError("Invalid delimited discovery table") from exc


def table_rows(suffix, raw):
    rows = []
    cells = characters = 0
    for row in _sheets(raw) if suffix == ".xlsx" else _delimited(suffix, raw):
        cells += len(row.cells)
        characters += sum(map(len, row.cells))
        if (len(rows) >= MAX_ROWS or cells > MAX_CELLS or len(row.cells) > MAX_COLUMNS
                or characters > MAX_EXTRACTED_CHARS):
            raise ValueError("Tabular review budget exceeded")
        rows.append(row)
    return rows


def _group_words(page):
    width, height = float(page.get("width")), float(page.get("height"))
    if not all(math.isfinite(value) and value > 0 for value in (width, height)):
        raise ValueError("Unbounded page geometry")
    words = []
    for word in page.findall("word"):
        left, top, right, bottom = (float(word.get(key)) for key in ("xMin", "yMin", "xMax", "yMax"))
        if not (0 <= left < right <= width and 0 <= top < bottom <= height):
            raise ValueError("Unresolved word box")
        words.append((top, left, right, bottom, word.text or ""))
    baseline, line = None, []
    for top, left, right, bottom, text in sorted(words):
        if baseline is None or abs(top - baseline) > 2.0:
            if line:
                yield sorted(line)
            baseline, line = top, []
        line.append((left, top, right, bottom, text))
    if line:
        yield sorted(line)


def pdf_rows(page, number):
    """Use actual word boxes. Column edges come from the printed table header."""
    starts = []
    pipe_delimited = False
    header_re = re.compile(r"\b(?:debits?|credits?|withdrawals?|deposits?|paid\s+(?:in|out)|amount|DR|CR)\b", re.I)
    for index, line in enumerate(_group_words(page), 1):
        box = (line[0][0], min(w[1] for w in line), max(w[2] for w in line), max(w[3] for w in line))
        text = " ".join(word[4] for word in line)
        if pipe_delimited or (not starts and "|" in text):
            if not pipe_delimited and re.search(r"\bbalance\b", text, re.I) and header_re.search(text):
                pipe_delimited = True
            values = [part.strip() for part in text.split("|")]
        else:
            if re.search(r"\bbalance\b", text, re.I) and header_re.search(text):
                starts = []
                for i, word in enumerate(line):
                    if not i or word[0] - line[i - 1][2] >= 8:
                        starts.append(word[0])
                if len(starts) < 3:
                    starts = [word[0] for word in line]
                if len(starts) > 128:
                    raise ValueError("Unsupported number of columns")
            if not starts or re.search(r"\bpage\s+\d+\s+(?:of|/)\s*\d+\b", text, re.I):
                values = [text]
            else:
                values = [""] * len(starts)
                column = 0
                for left, _, _, _, value in line:
                    while column + 1 < len(starts) and left >= starts[column + 1] - 3:
                        column += 1
                    values[column] = f"{values[column]} {value}".strip()
        yield Row(tuple(values), index, number, box=box)


class PDFTable:
    """Bound retained rows independently of the number of rendered pages."""

    def __init__(self):
        self.rows = []
        self.characters = 0
        self.truncated = False

    def __call__(self, number, page):
        if self.truncated:
            return
        if page is None:
            self.rows.append(Row((), 1, number, issue="page unreadable or visibility unresolved"))
            return
        try:
            for row in pdf_rows(page, number):
                self.characters += sum(map(len, row.cells))
                if self.characters > MAX_EXTRACTED_CHARS or len(self.rows) >= MAX_ROWS:
                    self.rows.append(Row((), row.number, number, issue="statement review budget exceeded"))
                    self.truncated = True
                    return
                self.rows.append(row)
        except (ValueError, TypeError, ArithmeticError):
            self.rows.append(Row((), 1, number, issue="unresolved page geometry"))


def records(rows, digest, *, required, aliases=None):
    """Read named cells from headed pages, retaining invalid rows as separate findings."""
    fields, items, gaps = None, [], []
    seen, recognized = set(), False
    aliases = aliases or {}
    for row in rows:
        names = [re.sub("[- ]+", "_", text.strip().casefold()) for text in row.cells]
        names = [aliases.get(name, name) for name in names]
        location = row.locator(digest)
        if row.page not in seen:
            seen.add(row.page)
            fields = None
        if required <= set(names):
            recognized = True
            if len(set(names)) < len(names) or not all(names):
                fields = None
                gaps.append(dict(**location, reason="missing or ambiguous table headings"))
            else:
                fields = names
        elif fields is not None and (any(row.cells) or row.issue):
            if row.issue or len(row.cells) > len(fields) or row.sheet == "" and len(row.cells) < len(fields):
                gaps.append(dict(**location, reason=row.issue or "irregular column count"))
                continue
            item = {key: row.cells[i] if i < len(row.cells) else "" for i, key in enumerate(fields)}
            items.append((item, location))
    if not recognized:
        return None
    if not items:
        gaps.append(dict(**rows[0].locator(digest), reason="no usable records"))
    return items, gaps

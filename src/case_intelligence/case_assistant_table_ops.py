"""Extracted table parsing, financial number normalization, and time-interval calculation helpers."""
from __future__ import annotations

import csv
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
import io
import re
from typing import Sequence

_COMMA_NUMBER_RE = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_EXTRACTED_ROW_RE = re.compile(r"^Row\s+\d+:\s+(.*)$")
_CELL_COORD_RE = re.compile(r"^([A-Za-z0-9]+):\s*(.*)$")
_XLSX_CELL_COORD_RE = re.compile(r"^([A-Za-z]+)\d+$")
_XLSX_SHEET_LOC_RE = re.compile(r"^(.+?),\s*rows\s+\d+[–-]\d+", re.IGNORECASE)
_MEDIA_OR_CLOCK_RE = re.compile(r"^(\d{1,3}):([0-5]\d)(?::([0-5]\d))?(?:\.(\d{1,6}))?$")


def format_decimal_value(value: Decimal, precision: int) -> str:
    """Format a finite Decimal with fixed precision, trimming trailing zeros."""
    quant = Decimal(1) if precision == 0 else Decimal("1." + "0" * precision)
    with localcontext() as ctx:
        ctx.prec = 64
        if not value.is_finite():
            raise ValueError("Calculation produced a non-finite result.")
        try:
            quantized = value.quantize(quant, rounding=ROUND_HALF_UP)
        except (InvalidOperation, ArithmeticError) as exc:
            raise ValueError("Calculation result is outside the supported precision range.") from exc
    text = format(quantized, "f")
    text = text.rstrip("0").rstrip(".") if "." in text else text
    return "0" if text in {"-0", ""} else text


def format_exact_decimal_value(value: Decimal, *, precision: int = 64) -> str:
    """Normalize an exact Decimal without lossy rounding."""
    with localcontext() as ctx:
        ctx.prec = precision
        if not value.is_finite():
            raise ValueError("Calculation produced a non-finite result.")
        if value == 0:
            return "0"
        text = format(value.normalize(), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def parse_decimal_value(
    raw: object,
    label: str,
    *,
    precision: int = 64,
    max_exponent: int = 24,
) -> Decimal:
    """Parse financial/tabular numbers including currency, percentages, and accounting negatives."""
    text = str(raw).strip()
    if not text:
        raise ValueError(f"Invalid numeric value for '{label}'.")
    accounting_negative = False
    if text.startswith("(") and text.endswith(")"):
        inner = text[1:-1].strip()
        if not inner:
            raise ValueError(f"Invalid numeric value for '{label}'.")
        accounting_negative = True
        text = inner
    text = re.sub(r"\s+", "", text)
    if text.endswith("%"):
        text = text[:-1]
    sign = ""
    if text.startswith(("+", "-")):
        sign = text[0]
        text = text[1:]
    if text.startswith(("$", "€", "£")):
        text = text[1:]
    elif text.endswith(("$", "€", "£")):
        text = text[:-1]
    if not text or (accounting_negative and sign == "-"):
        raise ValueError(f"Invalid numeric value for '{label}'.")
    final_sign = "-" if (accounting_negative or sign == "-") else ("+" if sign == "+" else "")
    if "," in text:
        if not _COMMA_NUMBER_RE.fullmatch(text):
            raise ValueError(f"Malformed comma grouping in numeric value for '{label}'.")
        text = text.replace(",", "")
    try:
        with localcontext() as ctx:
            ctx.prec = precision
            value = Decimal(f"{final_sign}{text}")
    except InvalidOperation as exc:
        raise ValueError(f"Invalid numeric value for '{label}'.") from exc
    if not value.is_finite():
        raise ValueError(f"Non-finite numeric value for '{label}'.")
    if value != 0 and abs(value.adjusted()) > max_exponent + 12:
        raise ValueError(f"Numeric value out of supported range for '{label}'.")
    return value


def _parse_iso_datetime(raw: str) -> datetime | None:
    stripped = raw.strip()
    if len(stripped) <= 10 or ("T" not in stripped and " " not in stripped):
        return None
    try:
        return datetime.fromisoformat(stripped)
    except ValueError:
        return None


def _parse_media_or_clock_seconds(raw: str) -> Decimal | None:
    match = _MEDIA_OR_CLOCK_RE.fullmatch(raw.strip())
    if not match:
        return None
    first = int(match.group(1))
    second = match.group(2)
    third = match.group(3)
    frac = f".{match.group(4)}" if match.group(4) else ""
    if third is not None:
        return Decimal(first) * Decimal(3600) + Decimal(int(second)) * Decimal(60) + Decimal(f"{third}{frac}")
    return Decimal(first) * Decimal(60) + Decimal(f"{second}{frac}")


def compute_time_delta(
    operation: str,
    first_raw: str,
    second_raw: str,
    *,
    precision: int = 6,
) -> tuple[str, str, str]:
    """Compute exact minutes_between or seconds_between over HH:MM:SS, MM:SS, or ISO-8601 datetimes."""
    if operation not in {"minutes_between", "seconds_between"}:
        raise ValueError(f"Unsupported time delta operation: {operation!r}.")
    dt1 = _parse_iso_datetime(first_raw)
    dt2 = _parse_iso_datetime(second_raw)
    if (dt1 is None) != (dt2 is None):
        raise ValueError(f"{operation} inputs must both be timestamps or both be ISO-8601 datetimes.")
    with localcontext() as ctx:
        ctx.prec = 64
        if dt1 is not None and dt2 is not None:
            if (dt1.tzinfo is None) != (dt2.tzinfo is None):
                raise ValueError(f"{operation} ISO-8601 datetimes must consistently include or omit timezone offsets.")
            td = dt2 - dt1
            delta_seconds = (
                Decimal(td.days) * Decimal(86400)
                + Decimal(td.seconds)
                + Decimal(td.microseconds) / Decimal(1_000_000)
            )
        else:
            s1 = _parse_media_or_clock_seconds(first_raw)
            s2 = _parse_media_or_clock_seconds(second_raw)
            if s1 is None or s2 is None:
                raise ValueError(
                    f"{operation} inputs must be valid HH:MM:SS, MM:SS, or ISO-8601 datetime values."
                )
            delta_seconds = s2 - s1
        if operation == "minutes_between":
            result = delta_seconds / Decimal(60)
            default_unit = "minutes"
        else:
            result = delta_seconds
            default_unit = "seconds"
    formatted = format_decimal_value(result, precision)
    expr = f"{second_raw.strip()} - {first_raw.strip()} = {formatted} {default_unit}"
    return expr, formatted, default_unit


def extract_sheet_name(location: str) -> str | None:
    """Extract worksheet title from an extracted XLSX location string."""
    match = _XLSX_SHEET_LOC_RE.match(location.strip())
    return match.group(1).strip() if match else None


def normalize_cell_coord(coord: str) -> str:
    """Normalize an Excel cell coordinate like B12 to its column letter."""
    match = _XLSX_CELL_COORD_RE.match(coord)
    return match.group(1).upper() if match else coord


def coord_order(coord: str) -> int:
    """Compute monotone column sort order for Excel letters or numeric column indices."""
    if coord.isdigit():
        return int(coord)
    if coord.isalpha():
        order = 0
        for ch in coord.upper():
            order = order * 26 + (ord(ch) - ord("A") + 1)
        return order
    return -1


def parse_extracted_cells(line: str) -> list[tuple[str, str]] | None:
    """Parse one `Row N: col: val | ...` extracted spreadsheet line strictly."""
    match = _EXTRACTED_ROW_RE.match(line)
    if not match:
        return None
    body = match.group(1)
    cells: list[tuple[str, str]] = []
    prev_order = 0
    for raw_cell in body.split(" | "):
        cm = _CELL_COORD_RE.match(raw_cell.strip())
        if not cm:
            return None
        coord = normalize_cell_coord(cm.group(1).strip())
        order = coord_order(coord)
        if order <= prev_order:
            return None
        prev_order = order
        cells.append((coord, cm.group(2).strip()))
    return cells if cells else None


def ensure_unique_headers(headers: Sequence[str]) -> list[str]:
    """Ensure table column headers are non-empty and case-insensitively unique."""
    cleaned = [str(h).strip() for h in headers if str(h).strip()]
    seen: set[str] = set()
    dupes: list[str] = []
    for col in cleaned:
        key = col.casefold()
        if key in seen and col not in dupes:
            dupes.append(col)
        seen.add(key)
    if dupes:
        raise ValueError(
            f"Table contains duplicate column header(s): {', '.join(dupes)}; disambiguate headers before querying."
        )
    return cleaned


def parse_table_sections(
    sections: Sequence[tuple[str, str, str]],
) -> tuple[list[str], list[tuple[dict[str, str], str, str]]]:
    """Parse extracted XLSX or CSV/TSV text sections into headers and tagged rows."""
    tagged_lines: list[tuple[str, str, str]] = []
    for loc, ver, text in sections:
        for raw in text.splitlines():
            stripped = raw.strip()
            if stripped:
                tagged_lines.append((stripped, loc, ver))
    if not tagged_lines:
        return [], []
    first_line = tagged_lines[0][0]
    header_cells = parse_extracted_cells(first_line)
    if header_cells is not None:
        coord_headers = [(coord, col) for coord, col in header_cells if col]
        headers = ensure_unique_headers([col for _, col in coord_headers])
        rows: list[tuple[dict[str, str], str, str]] = []
        for line, loc, ver in tagged_lines[1:]:
            if line.startswith("Row 1:"):
                raise ValueError(
                    "Table source spans multiple worksheets or separate header blocks; specify 'sheet' to query one worksheet."
                )
            parsed = parse_extracted_cells(line)
            if parsed is None:
                raise ValueError(
                    "Extracted table row contains ambiguous cell delimiters and cannot be aggregated reliably."
                )
            by_coord = dict(parsed)
            rows.append(({col: by_coord.get(coord, "") for coord, col in coord_headers}, loc, ver))
        return headers, rows
    delim = "\t" if first_line.count("\t") > first_line.count(",") else ","
    header_reader = csv.reader(io.StringIO(first_line), delimiter=delim)
    headers = ensure_unique_headers(next(header_reader, []))
    rows = []
    for line, loc, ver in tagged_lines[1:]:
        vals = next(csv.reader(io.StringIO(line), delimiter=delim), [])
        row = {col: (vals[idx].strip() if idx < len(vals) else "") for idx, col in enumerate(headers)}
        rows.append((row, loc, ver))
    return headers, rows


def parse_table_rows(text: str) -> tuple[list[str], list[dict[str, str]]]:
    """Parse raw single-block CSV/TSV/extracted text into headers and row mappings."""
    cols, tagged = parse_table_sections([("Line 1", "", text)])
    return cols, [row for row, _, _ in tagged]

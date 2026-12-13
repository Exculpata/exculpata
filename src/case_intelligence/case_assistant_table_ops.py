"""Extracted table parsing, financial number normalization, and time-interval calculation helpers."""
from __future__ import annotations

import csv
from decimal import Decimal, Inexact, InvalidOperation, ROUND_HALF_UP, localcontext
import hashlib
import io
from pathlib import Path
import re
from typing import Iterator, Sequence

from .evidence_clock_values import parse_iso_datetime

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
        if len(value.as_tuple().digits) > precision:
            raise ValueError("Exact calculation exceeds the supported number of digits.")
        text = format(value, "f")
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


def aggregate_decimal_values(operation: str, values: Sequence[Decimal], *, precision: int = 6) -> str:
    """Reject an inexact intermediate total. Only a displayed average may be rounded."""
    if not values:
        raise ValueError("An aggregate requires at least one input.")
    if operation in ("min", "max"):
        return format_exact_decimal_value(min(values) if operation == "min" else max(values))
    if operation not in ("sum", "avg"):
        raise ValueError("Unsupported decimal aggregate.")
    with localcontext() as ctx:
        ctx.prec = 64
        ctx.traps[Inexact] = True
        total = sum(values, Decimal(0))
        if operation == "sum":
            return format_exact_decimal_value(total)
        ctx.traps[Inexact] = False
        return format_decimal_value(total / Decimal(len(values)), precision)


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
    dt1 = parse_iso_datetime(first_raw)
    dt2 = parse_iso_datetime(second_raw)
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


def table_format(source_name: str, media_type: str) -> str:
    """Identify native cell formats from the admitted filename and media type."""
    suffix = Path(source_name).suffix.casefold()
    if suffix == ".csv" or media_type == "text/csv":
        return "csv"
    if suffix == ".tsv" or media_type == "text/tab-separated-values":
        return "tsv"
    if suffix == ".xlsx" or "spreadsheetml" in media_type:
        return "xlsx"
    return ""


def read_table_cells(
    original: Path | bytes, digest: str, kind: str, locations: Sequence[str], version: str, sheet: str,
) -> tuple[list[str], list[tuple[dict[str, str], str, str]], str]:
    """Query and replay the same original cells, including pipes and embedded line breaks.

    Locations follow the extraction order. Entirely empty row blocks have no unit.
    """
    from .extended_extract import (
        MAX_CELLS, MAX_COLUMNS, MAX_ROWS, MAX_TEXT_CONTAINER_BYTES, ROWS_PER_SECTION,
        _cell_text, extract_xlsx, extract_xlsx_structured,
    )
    from .pilot_uploads import PilotStore

    if not locations or len(locations) > 500 or len(set(locations)) != len(locations):
        raise ValueError("Table source exceeds complete-aggregation coverage bounds.")
    raw = PilotStore._read_regular_file(original, MAX_TEXT_CONTAINER_BYTES) if isinstance(original, Path) else original
    if not isinstance(raw, bytes) or len(raw) > MAX_TEXT_CONTAINER_BYTES or hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Original table integrity check failed.")
    if kind == "xlsx":
        # Worksheet labels are not part of the displayed Page N citation.
        sections = extract_xlsx(io.BytesIO(raw))
        chosen, columns, rows, header = extract_xlsx_structured(io.BytesIO(raw), sheet=sheet)
        blocks = {}
        for section, loc in zip(sections, locations, strict=True):
            match = re.fullmatch(r"(.+), rows (\d+)[–-]\d+", section.label)
            if match and match.group(1) == chosen:
                block = (int(match.group(2)) - 1) // ROWS_PER_SECTION
                if block in blocks:
                    raise ValueError("Duplicate worksheet row range.")
                blocks[block] = loc

        def location(num: int) -> str:
            block = (num - 1) // ROWS_PER_SECTION
            if block not in blocks:
                raise ValueError("Missing spreadsheet row range.")
            return blocks[block]

        return columns, [(row, location(num), version) for row, num in rows], location(header)
    if kind not in {"csv", "tsv"} or b"\x00" in raw:
        raise ValueError("Malformed delimited table.")
    if sheet:
        raise ValueError("Delimited tables do not contain worksheets.")
    tagged = []
    header_vals = []
    header_loc = ""
    blocks = {}
    cell_count = 0
    try:
        text = raw.decode("utf-8-sig", errors="strict")
        reader = csv.reader(io.StringIO(text), delimiter="\t" if kind == "tsv" else ",", strict=True)
        for num, row in enumerate(reader, 1):
            cell_count += len(row)
            if num > MAX_ROWS or len(row) > MAX_COLUMNS or cell_count > MAX_CELLS:
                raise ValueError("Table source exceeds complete-aggregation coverage bounds.")
            values = [_cell_text(v) for v in row]
            if not any(values):
                continue
            index = blocks.setdefault((num - 1) // ROWS_PER_SECTION, len(blocks))
            if index >= len(locations):
                raise ValueError("Missing delimited table row range.")
            loc = locations[index]
            if not header_vals:
                ensure_unique_headers(values)
                header_vals, header_loc = values, loc
                continue
            cells = {col: values[i] if i < len(values) else "" for i, col in enumerate(header_vals) if col}
            tagged.append((cells, loc, version))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError("Malformed delimited table.") from exc
    if len(blocks) != len(locations):
        raise ValueError("Unexpected delimited table row range.")
    return [h for h in header_vals if h], tagged, header_loc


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


_LEDGER_FIELDS = frozenset({
    "account", "date", "transaction_id", "symbol", "currency", "shares", "position", "split",
    "outstanding", "amount", "from_account", "to_account", "debit", "credit", "balance",
})
_LEDGER_ALIASES = {
    "account_id": "account", "holder": "account", "shareholder": "account", "owner": "account",
    "as_of": "date", "effective": "date", "effective_date": "date", "trade_date": "date",
    "transaction_date": "date", "posted_date": "date", "shares_outstanding": "outstanding",
    "outstanding_shares": "outstanding", "share_change": "shares", "share_delta": "shares",
    "split_factor": "split", "shares_held": "position", "holdings": "position",
    "wire_id": "transaction_id", "trade_id": "transaction_id", "id": "transaction_id",
}
_DATED_ENTRY = re.compile(
    r"(\d{4}-\d{2}-\d{2})\s+([\w.-]+)\s+"
    r"(shares|outstanding|split|position|amount|debit|credit|balance)\s*[:=]?\s+"
    r"([^\s]+)", re.IGNORECASE,
)


def _field_name(raw: str) -> str:
    name = re.sub(r"[\s-]+", "_", raw.strip().casefold())
    return _LEDGER_ALIASES.get(name, name)


def _ledger_header(columns: list[str]) -> bool:
    if "date" not in columns or not {"account", "from_account", "to_account"}.intersection(columns):
        return False
    if len(set(columns)) != len(columns):
        raise ValueError("Ambiguous columns in ledger. Separate the duplicated fields.")
    return True


def ledger_rows(pages: Sequence[str]) -> Iterator[tuple[dict[str, str], int]]:
    """Yield typed ledger fields and the exact section index. Ignore arbitrary prose."""
    extracted = [(str(i), "", text) for i, text in enumerate(pages)]
    first = next((line.strip() for text in pages for line in text.splitlines() if line.strip()), "")
    if parse_extracted_cells(first):
        columns, tagged = parse_table_sections(extracted)
        if _ledger_header([_field_name(c) for c in columns]):
            for row, section, _ in tagged:
                yield {_field_name(c): val for c, val in row.items()}, int(section)
        return
    for index, text in enumerate(pages):
        header = []
        delimiter = ""
        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                continue
            dated = _DATED_ENTRY.fullmatch(line)
            if dated:
                day, account, field, value = dated.groups()
                yield {"date": day, "account": account, field.casefold(): value}, index
                continue
            if "=" in line and ";" in line:
                heading, sep, rest = line.partition(":")
                kind = heading.strip().casefold() if sep else ""
                pairs = (rest if kind in {"position", "trade", "wire"} else line).split(";")
                fields = {}
                for pair in pairs:
                    key, equals, val = pair.partition("=")
                    name = _field_name(key)
                    if not equals or name not in _LEDGER_FIELDS or name in fields:
                        fields = {}
                        break
                    fields[name] = val.strip()
                if fields and _ledger_header(list(fields)):
                    if kind == "position" and "shares" in fields and "position" not in fields:
                        fields["position"] = fields.pop("shares")
                    yield fields, index
                continue
            if not header or re.match(r"(?:date|account|holder|from_account)\b", line, re.I):
                delim = next((s for s in ("\t", "|", ",") if s in line), "")
                names = [_field_name(c) for c in line.split(delim or None)]
                if _ledger_header(names):
                    header, delimiter = names, delim
                    continue
            if header:
                cells = next(csv.reader([line], delimiter=delimiter, strict=True)) if delimiter else line.split()
                if len(cells) == len(header):
                    yield dict(zip(header, (cell.strip() for cell in cells), strict=True)), index
                elif re.match(r"\d{4}-", line):
                    raise ValueError("Malformed ledger row. Verify column boundaries.")

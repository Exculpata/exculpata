"""Versioned, digest-checked tabular inputs for deterministic matter calculations."""

from __future__ import annotations

from collections import defaultdict
import csv
from hashlib import sha256
import re
from typing import Mapping, Sequence

from .case_assistant_calculations import AssistantToolError, SourceRef
from .case_assistant_table_ops import parse_extracted_cells, parse_table_sections
from .case_assistant_verification import is_directive


def checked_pages(
    spans: Sequence[Mapping[str, str]],
) -> dict[str, list[tuple[SourceRef, str]]]:
    pages = defaultdict(list)
    seen = {}
    versions = {}
    for span in spans:
        ref = SourceRef(*(span.get(k, "") for k in SourceRef.__annotations__))
        if not all(
            isinstance(span.get(k), str) and span[k].strip()
            for k in SourceRef.__annotations__
        ):
            raise AssistantToolError(
                "Missing source version, location or excerpt digest."
            )
        text = span["text"]
        if (
            not isinstance(text, str)
            or sha256(text.encode()).hexdigest() != ref.excerpt_digest
        ):
            raise AssistantToolError("Excerpt digest mismatch. Re-read the original.")
        if (
            versions.setdefault(ref.document_id, ref.source_version_id)
            != ref.source_version_id
        ):
            raise AssistantToolError(
                "Conflicting source versions. Re-read the original."
            )
        key = ref.document_id, ref.location
        if key in seen:
            if seen[key] != ref:
                raise AssistantToolError(
                    "Conflicting references at one source location."
                )
            continue
        seen[key] = ref
        pages[ref.document_id].append((ref, text))
    return dict(sorted(pages.items()))


def _check_frame(lines):
    if parse_extracted_cells(lines[0]):
        return
    delimiter = "\t" if lines[0].count("\t") > lines[0].count(",") else ","
    width = None
    for line in lines:
        cells = next(csv.reader([line], delimiter=delimiter, strict=True))
        if width is None:
            if any(not cell.strip() for cell in cells):
                raise ValueError("Missing column name.")
            width = len(cells)
        if width != len(cells):
            raise ValueError("Inconsistent delimited row width.")


def table_rows(pages, columns: set[str], gaps: list[str], *, alternative: set[str] | None = None):
    """Reject a malformed table as a unit so a shifted cell cannot become a fact."""
    headings = (columns, alternative) if alternative else (columns,)
    for key, group in pages.items():
        lines = [
            line.strip()
            for _, text in group
            for line in text.splitlines()
            if line.strip()
        ]
        if not lines:
            continue
        first = re.sub(r"[- ]+", "_", lines[0].casefold())
        if not any(all(column in first for column in group_names) for group_names in headings):
            continue
        try:
            _check_frame(lines)
            names, rows = parse_table_sections(
                [
                    (str(i), ref.source_version_id, text)
                    for i, (ref, text) in enumerate(group)
                ]
            )
            normalized = [
                re.sub(r"[- ]+", "_", col.strip().casefold()) for col in names
            ]
            if len(set(normalized)) != len(normalized):
                raise ValueError("Ambiguous columns.")
        except (csv.Error, ValueError):
            gaps.append(f"{key}: ambiguous table framing. Review the original.")
            continue
        if not any(group_names.issubset(normalized) for group_names in headings):
            continue
        for row, loc, _ in rows:
            if any(is_directive(value) for value in row.values()):
                gaps.append(
                    f"{key}: instruction-like row omitted. Review the original."
                )
                continue
            yield {k: row[col] for k, col in zip(normalized, names, strict=True)}, group[int(loc)][0]

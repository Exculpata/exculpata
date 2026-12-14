"""Matter-scoped, read-only discovery tools and deterministic calculation receipts."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
import inspect
import math
import re
import time
from types import MappingProxyType
from typing import Mapping, Protocol, Sequence

from .case_assistant_calculations import (
    ALLOWED_CALC_OPS, MAX_CALC_INPUTS, AssistantAccessError, AssistantToolError,
    CalculationInput, CalculationReceipt, SourceRef, run_calculation,
    _parse_decimal, _format_exact_decimal,
)
from .case_assistant_ledger import reconcile_ledger
from .evidence_clocks import account_clocks
from .case_assistant_table_ops import (
    aggregate_decimal_values, ensure_unique_headers as _ops_ensure_unique_headers,
    extract_sheet_name as _extract_sheet_name, parse_table_sections as _ops_parse_table_sections,
    read_table_cells, table_format,
)
from .case_assistant_verification import (
    SOURCE_REF_ITEM_SCHEMA, resolve_calc_source_refs, source_ref_dict,
)

ALLOWED_TOOLS = frozenset({
    "list_sources", "search_discovery", "read_source", "get_case_knowledge",
    "calculate", "query_table", "read_email_thread", "read_transcript_window",
    "inspect_production", "get_evidence_graph", "list_witness_inconsistencies",
    "audit_missing_references", "cross_reference_entity", "read_full_text_findings",
    "inspect_page_image", "reconcile_ledger",
    "stress_test_theory", "compare_productions", "inspect_artifact", "solve_movement", "reconcile_flows",
})
ALLOWED_TABLE_AGG_OPS = frozenset({"count", "sum", "min", "max", "avg"})
ALLOWED_KNOWLEDGE_SECTIONS = frozenset({"all", "entities", "assertions", "timeline", "case_theory", "notes", "purpose"})
MAX_LIST_LIMIT, MAX_SEARCH_LIMIT, MAX_EXCERPT_CHARS, MAX_TABLE_GROUPS = 100, 50, 4_000, 100


@dataclass(frozen=True)
class SourceSummary:
    document_id: str; source_name: str; kind: str; status: str
    page_count: int = 0; path: str = ""; bates: str = ""; status_detail: str = ""

@dataclass(frozen=True)
class SearchHit:
    document_id: str; source_name: str; location: str; excerpt: str
    score: float = 0.0; source_version_id: str = ""; excerpt_digest: str = ""; evidence_kind: str = "document"
    document_anchor_only: bool = False

@dataclass(frozen=True)
class SearchResponse:
    hits: tuple[SearchHit, ...]
    total_matches: int
    offset: int = 0
    has_more: bool = False
    excluded_unavailable_count: int = 0
    coverage_gaps: tuple[tuple[str, str], ...] = ()

@dataclass(frozen=True)
class SourcePage:
    page_number: int; location: str; text: str
    source_version_id: str = ""; excerpt_digest: str = ""

@dataclass(frozen=True)
class SourceReadResult:
    document_id: str; source_name: str; total_pages: int
    pages: tuple[SourcePage, ...]; truncated: bool = False

@dataclass(frozen=True)
class ToolCallRecord:
    call_id: str; tool_name: str; arguments: Mapping[str, object]; status: str; elapsed_ms: int
    cited_refs: tuple[SourceRef, ...] = (); receipt: CalculationReceipt | None = None; error: str = ""


class MatterToolBackend(Protocol):
    def authorize(self, matter_id: str, actor_id: str) -> bool: ...
    def verify_original(self, matter_id: str, document_id: str) -> None: ...
    def list_sources(self, matter_id: str, *, query: str = "", kind: str = "", status: str = "",
                     offset: int = 0, limit: int = 50,
                     document_ids: frozenset[str] | None = None) -> tuple[Sequence[SourceSummary], int]: ...
    def search_discovery(self, matter_id: str, query: str, *, mode: str = "hybrid",
                         limit: int = 20, offset: int = 0, case_sensitive: bool = False,
                         document_ids: frozenset[str] | None = None) -> SearchResponse | Sequence[SearchHit]: ...
    def read_source(self, matter_id: str, document_id: str, *, start_page: int = 1,
                    end_page: int | None = None) -> SourceReadResult | None: ...
    def get_case_knowledge(self, matter_id: str, *, section: str = "all", limit: int = 50,
                           document_ids: frozenset[str] | None = None) -> Mapping[str, object]: ...


def _tool_spec(name: str, description: str, properties: dict[str, object], required: Sequence[str] = ()) -> dict[str, object]:
    params: dict[str, object] = {"type": "object", "additionalProperties": False, "properties": properties}
    if required:
        params["required"] = list(required)
    return {"name": name, "description": description, "parameters": params}


_DOCUMENTS = {"type": "array", "items": {"type": "string", "minLength": 1}}
_TRIAL_TOOLS = {
    "stress_test_theory": {"document_ids", "theory", "witness"},
    "compare_productions": {"document_ids"},
    "inspect_artifact": {"document_id"},
    "solve_movement": {"document_ids"},
    "reconcile_flows": {"document_ids"},
}


TOOL_DEFINITIONS: tuple[dict[str, object], ...] = (
    _tool_spec("stress_test_theory", "Inspect a charging matrix, potential challenges, contrary accounts and draft examination questions. Only previously linked, attributed discovery can support the draft.", {
        "theory": {"type": "string", "maxLength": 2000}, "witness": {"type": "string", "maxLength": 240},
        "document_ids": _DOCUMENTS}),
    _tool_spec("compare_productions", "Check for changed labels, missing ranges, partial deliveries and identical bytes in tagged discovery.", {"document_ids": _DOCUMENTS}),
    _tool_spec("inspect_artifact", "Inspect a verified original for document or recording anomalies and inventory nested attachments. Leads only.",
               {"document_id": {"type": "string", "minLength": 1}}, ("document_id",)),
    _tool_spec("solve_movement", "Check structured movement and communication observations. Select recordings, calibration tables and reports together for an uncertainty timeline. Never infer identity.",
               {"document_ids": _DOCUMENTS}, ("document_ids",)),
    _tool_spec("reconcile_flows", "Trace linked wire confirmations and ownership through tagged discovery tables, with calculation dependencies.",
               {"document_ids": _DOCUMENTS}, ("document_ids",)),
    _tool_spec("list_sources", "List matter discovery sources, kinds, Bates IDs/ranges, and unavailable/failed files.", {
        "query": {"type": "string", "maxLength": 200}, "bates": {"type": "string", "maxLength": 128},
        "kind": {"type": "string", "maxLength": 64},
        "status": {"type": "string", "maxLength": 32}, "offset": {"type": "integer", "minimum": 0},
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST_LIMIT}}),
    _tool_spec("search_discovery", "Search authorized discovery. Exact queries support phrases, AND/OR/NOT, "
               "NEAR/n, ONEAR/n, * and ? wildcards and role, kind, collection, bates, date, from, to, speaker "
               "fields. A document_anchor_only result requires reading the source before citing it.", {
        "query": {"type": "string", "minLength": 1, "maxLength": 512}, "mode": {"type": "string", "enum": ["hybrid", "exact"]},
        "case_sensitive": {"type": "boolean", "description": "Require matching case for exact queries."},
        "offset": {"type": "integer", "minimum": 0},
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_SEARCH_LIMIT},
        "document_ids": {"type": "array", "items": {"type": "string"}}}, required=("query",)),
    _tool_spec("read_source", "Read full pages, units, or email attachment content from one authorized matter source by document_id or produced Bates label/range.", {
        "document_id": {"type": "string", "minLength": 1, "maxLength": 128},
        "bates": {"type": "string", "minLength": 1, "maxLength": 128},
        "attachment": {"type": "string", "minLength": 1, "maxLength": 240},
        "start_page": {"type": "integer", "minimum": 1}, "end_page": {"type": "integer", "minimum": 1},
        "char_offset": {"type": "integer", "minimum": 0}}),
    _tool_spec("get_case_knowledge", "Read saved entities, assertions, timeline events, case theory, or matter notes.", {
        "section": {"type": "string", "enum": sorted(ALLOWED_KNOWLEDGE_SECTIONS)},
        "offset": {"type": "integer", "minimum": 0},
        "limit": {"type": "integer", "minimum": 1, "maximum": 100}}),
    _tool_spec("reconcile_ledger", "Join selected CSV/XLSX ledgers, PDF tables, inspected scans and dated email adjustments by exact account and ISO date. Returns signed flows or share balances, split-adjusted percentages, receipt IDs and required gaps. Supply document IDs only, never values.", {
        "document_ids": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
        "account": {"type": "string", "maxLength": 120}}, required=("document_ids",)),
    _tool_spec("calculate", "Run exact deterministic arithmetic or date/time interval math over labeled inputs. Use a receipt_id with its exact value for derived inputs. For direct evidence copy exact source_ref fields (document_id, source_name, location, source_version_id) from read_source, query_table, or search_discovery.", {
        "operation": {"type": "string", "enum": sorted(ALLOWED_CALC_OPS)},
        "inputs": {"type": "array", "minItems": 1, "maxItems": MAX_CALC_INPUTS, "items": {
            "type": "object", "additionalProperties": False, "required": ["label", "value"],
            "properties": {"label": {"type": "string", "minLength": 1, "maxLength": 120},
                           "value": {"type": "string", "minLength": 1, "maxLength": 64},
                           "receipt_id": {"type": "string", "minLength": 1},
                           "source_refs": {"type": "array", "items": dict(SOURCE_REF_ITEM_SCHEMA)}}}},
        "unit": {"type": "string", "maxLength": 32}, "precision": {"type": "integer", "minimum": 0, "maximum": 12}}, required=("operation", "inputs")),
    _tool_spec("query_table", "Filter, sort, group, and compute exact Decimal column aggregates (count, sum, min, max, avg) over CSV/TSV/XLSX rows.", {
        "document_id": {"type": "string", "minLength": 1, "maxLength": 128},
        "sheet": {"type": "string", "maxLength": 120},
        "filters": {"type": "object"}, "group_by": {"type": "string", "maxLength": 120},
        "aggregate_column": {"type": "string", "maxLength": 120},
        "aggregate_op": {"type": "string", "enum": sorted(ALLOWED_TABLE_AGG_OPS)},
        "sort_by": {"type": "string", "maxLength": 120},
        "sort_order": {"type": "string", "enum": ["asc", "desc"]},
        "precision": {"type": "integer", "minimum": 0, "maximum": 12},
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST_LIMIT}}, required=("document_id",)),
    _tool_spec("read_email_thread", "Read the linked email thread containing an authorized email source with pagination.", {
        "document_id": {"type": "string", "minLength": 1, "maxLength": 128},
        "offset": {"type": "integer", "minimum": 0},
        "limit": {"type": "integer", "minimum": 1, "maximum": 50}}, required=("document_id",)),
    _tool_spec("read_transcript_window", "Read timestamped transcript cues within a start/end second range.", {
        "document_id": {"type": "string", "minLength": 1, "maxLength": 128},
        "start_seconds": {"type": "number", "minimum": 0}, "end_seconds": {"type": "number", "minimum": 0},
        "offset": {"type": "integer", "minimum": 0},
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST_LIMIT}}, required=("document_id",)),
    _tool_spec("inspect_production", "Inspect production counts, failed files, DAT/OPT/LFP/DII load-file coverage, and Bates gaps.", {
        "load_file_document_id": {"type": "string", "maxLength": 128},
        "include_gaps": {"type": "boolean"}}),
    _tool_spec("get_evidence_graph", "Traverse an entity's saved aliases, assertions, roles, and supporting vs. competing accounts.", {
        "entity_id": {"type": "string", "maxLength": 128},
        "name_query": {"type": "string", "maxLength": 200},
        "page": {"type": "integer", "minimum": 1, "maximum": 50}}),
    _tool_spec("list_witness_inconsistencies", "Compare attributed event accounts for clock, location, quantity, visibility, color and direction differences. Review raw times and signed elapsed seconds.", {
        "offset": {"type": "integer", "minimum": 0}, "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST_LIMIT}}),
    _tool_spec("audit_missing_references", "Audit missing or unproduced Bates references cited inside discovery text alongside failed/unreadable sources and production gaps.", {
        "offset": {"type": "integer", "minimum": 0}, "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST_LIMIT}}),
    _tool_spec("cross_reference_entity", "Sweep an entity and its saved aliases across discovery sources with pagination and exact source references.", {
        "entity_id": {"type": "string", "maxLength": 120}, "name_query": {"type": "string", "maxLength": 200},
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_SEARCH_LIMIT}, "offset": {"type": "integer", "minimum": 0}}),
    _tool_spec("read_full_text_findings", "Read saved whole-collection review runs, per-document decisions, and explicit coverage counts.", {
        "run_id": {"type": "string", "maxLength": 120}, "decision_filter": {"type": "string", "maxLength": 32},
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIST_LIMIT}, "offset": {"type": "integer", "minimum": 0}}),
    _tool_spec("inspect_page_image", "Inspect a digest-verified original image or single PDF page with bounded bytes and exact source provenance.", {
        "document_id": {"type": "string", "minLength": 1, "maxLength": 120}, "page": {"type": "integer", "minimum": 1, "maximum": 5000},
        "focus": {"type": "string", "maxLength": 400}}, required=("document_id",)),
)

def openai_tool_schemas() -> list[dict[str, object]]:
    return [{"type": "function", "function": dict(defn)} for defn in TOOL_DEFINITIONS]

def ollama_tool_schemas() -> list[dict[str, object]]:
    return openai_tool_schemas()

def _freeze_value(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze_value(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_value(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_freeze_value(v) for v in value)
    return value

def _int_arg(args: Mapping[str, object], key: str, default: int, *, minimum: int, maximum: int | None = None) -> int:
    raw = args.get(key, default)
    if type(raw) is not int or raw < minimum or (maximum is not None and raw > maximum):
        raise AssistantToolError(f"'{key}' must be an integer in range.")
    return raw

_ALLOWED_FILTER_OPS = frozenset({"min", "max"})


def _ensure_unique_headers(headers: Sequence[str]) -> list[str]:
    try:
        return _ops_ensure_unique_headers(headers)
    except ValueError as exc:
        raise AssistantToolError(str(exc)) from exc


def _parse_table_sections(
    sections: Sequence[tuple[str, str, str]],
) -> tuple[list[str], list[tuple[dict[str, str], str, str]]]:
    try:
        return _ops_parse_table_sections(sections)
    except ValueError as exc:
        raise AssistantToolError(str(exc)) from exc


def _parse_table_rows(text: str) -> tuple[list[str], list[dict[str, str]]]:
    cols, tagged = _parse_table_sections([("Line 1", "", text)])
    return cols, [row for row, _, _ in tagged]


def _sort_table_rows(
    matched: list[tuple[dict[str, str], str, str]], sort_by: str, sort_order: str,
) -> list[tuple[dict[str, str], str, str]]:
    if sort_order not in {"asc", "desc"}:
        raise AssistantToolError(f"Unsupported sort_order: {sort_order!r}. Use 'asc' or 'desc'.")
    reverse = sort_order == "desc"
    non_empty = [r.get(sort_by, "").strip() for r, _, _ in matched if r.get(sort_by, "").strip()]
    numeric_keys: list[Decimal | None] | None = []
    for r, _, _ in matched:
        raw = r.get(sort_by, "").strip()
        if not raw:
            numeric_keys.append(None)
            continue
        try:
            numeric_keys.append(_parse_decimal(raw, sort_by))
        except AssistantToolError:
            numeric_keys = None
            break
    if non_empty and numeric_keys is not None:
        populated = [(idx, numeric_keys[idx], matched[idx]) for idx in range(len(matched)) if numeric_keys[idx] is not None]
        blanks = [matched[idx] for idx in range(len(matched)) if numeric_keys[idx] is None]
        populated.sort(key=lambda item: item[1], reverse=reverse)
        return [item[2] for item in populated] + blanks
    populated_txt = [(idx, matched[idx][0].get(sort_by, "").strip().casefold(), matched[idx]) for idx in range(len(matched)) if matched[idx][0].get(sort_by, "").strip()]
    blanks_txt = [matched[idx] for idx in range(len(matched)) if not matched[idx][0].get(sort_by, "").strip()]
    populated_txt.sort(key=lambda item: item[1], reverse=reverse)
    return [item[2] for item in populated_txt] + blanks_txt


def _compute_table_aggregate(
    document_id: str, source_name: str, rows: Sequence[tuple[dict[str, str], str, str]], *,
    columns: Sequence[str], aggregate_op: str, aggregate_column: str, precision: int,
    receipt_id: str, default_loc: str, default_ver: str, group_label: str = "",
) -> tuple[str, CalculationReceipt]:
    scope_suffix = f" [group={group_label}]" if group_label else ""
    if aggregate_op == "count":
        if len(rows) > MAX_CALC_INPUTS:
            raise AssistantToolError(
                f"Row count over {len(rows)} matched rows exceeds auditable receipt limit ({MAX_CALC_INPUTS}); narrow filters."
            )
        val = str(len(rows))
        count_inputs = tuple(
            CalculationInput(f"row-{i}", "1", (SourceRef(document_id, source_name, rloc, rver),))
            for i, (_, rloc, rver) in enumerate(rows, 1)
        )
        if not count_inputs:
            count_inputs = (CalculationInput("matched_rows", "0", (SourceRef(document_id, source_name, default_loc, default_ver),)),)
        return val, CalculationReceipt(receipt_id, "count", f"count({source_name}{scope_suffix}) = {val}", val, "rows", count_inputs)
    if not aggregate_column or aggregate_column not in columns:
        raise AssistantToolError(f"Aggregate column {aggregate_column!r} not found in table.")
    val_rows = [
        (_parse_decimal(r.get(aggregate_column, ""), aggregate_column), rloc, rver)
        for r, rloc, rver in rows if r.get(aggregate_column, "")
    ]
    if not val_rows:
        raise AssistantToolError(f"No numeric values matched for column {aggregate_column!r}{scope_suffix}.")
    if len(val_rows) > MAX_CALC_INPUTS:
        raise AssistantToolError(
            f"Aggregate over {len(val_rows)} values exceeds auditable receipt limit ({MAX_CALC_INPUTS}); narrow filters."
        )
    try:
        formatted = aggregate_decimal_values(aggregate_op, [v for v, _, _ in val_rows], precision=precision)
    except (ValueError, ArithmeticError) as exc:
        raise AssistantToolError("Table calculation exceeded supported numeric bounds.") from exc
    return formatted, CalculationReceipt(
        receipt_id, aggregate_op, f"{aggregate_op}({aggregate_column}{scope_suffix} over {len(val_rows)} rows) = {formatted}",
        formatted, "", tuple(
            CalculationInput(f"row-{i}", _format_exact_decimal(v), (SourceRef(document_id, source_name, rloc, rver),))
            for i, (v, rloc, rver) in enumerate(val_rows, 1)
        ), precision if aggregate_op == "avg" else -1,
    )


def _next_receipt_id(base_receipt_id: str, offset: int) -> str:
    if offset == 0:
        return base_receipt_id
    match = re.fullmatch(r"(.+?)(\d+)", base_receipt_id)
    if match:
        return f"{match.group(1)}{int(match.group(2)) + offset}"
    return f"{base_receipt_id}-{offset + 1}"


def query_table_rows(
    document_id: str, source_name: str, text: str = "", *, filters: Mapping[str, object] | None = None,
    aggregate_column: str = "", aggregate_op: str = "", group_by: str = "",
    sort_by: str = "", sort_order: str = "asc", precision: int = 6, limit: int = 50,
    source_version_id: str = "", location: str = "Line 1", receipt_id: str = "calc-1",
    sections: Sequence[tuple[str, str, str]] | None = None, sheet: str = "",
    preparsed: tuple[Sequence[str], Sequence[tuple[dict[str, str], str, str]]] | None = None,
    header_location: str = "", header_source_version_id: str = "",
    extra_receipts: list[CalculationReceipt] | None = None,
) -> tuple[dict[str, object], CalculationReceipt | None]:
    """Filter, sort, group, and compute exact Decimal aggregates over CSV/TSV/XLSX rows with provenance."""
    if aggregate_op and aggregate_op not in ALLOWED_TABLE_AGG_OPS:
        raise AssistantToolError(f"Unsupported table aggregate operation: {aggregate_op!r}.")
    if type(precision) is not int or not 0 <= precision <= 12:
        raise AssistantToolError("precision must be an integer between 0 and 12.")
    if sort_order not in {"asc", "desc"}:
        raise AssistantToolError(f"Unsupported sort_order: {sort_order!r}. Use 'asc' or 'desc'.")
    if preparsed is not None:
        columns = _ensure_unique_headers(preparsed[0])
        all_rows = [(dict(r), str(loc), str(ver)) for r, loc, ver in preparsed[1]]
        section_list = [(location, source_version_id, "")]
        hdr_loc = header_location or location
        hdr_ver = header_source_version_id or source_version_id
    else:
        section_list = list(sections) if sections is not None else [(location, source_version_id, text)]
        detected_sheets = list(dict.fromkeys(
            name for loc, _, _ in section_list if (name := _extract_sheet_name(loc)) is not None
        ))
        requested_sheet = sheet.strip()
        if requested_sheet:
            filtered_sections = [
                sec for sec in section_list
                if (name := _extract_sheet_name(sec[0])) is not None and name.casefold() == requested_sheet.casefold()
            ]
            if not filtered_sections:
                avail = ", ".join(detected_sheets) if detected_sheets else "none"
                raise AssistantToolError(f"Worksheet {requested_sheet!r} not found (available: {avail}).")
            section_list = filtered_sections
        elif len(detected_sheets) > 1:
            raise AssistantToolError(
                f"Workbook contains multiple worksheets ({', '.join(detected_sheets)}); specify 'sheet' to query one worksheet."
            )
        columns, all_rows = _parse_table_sections(section_list)
        first_nonempty = next(
            ((loc, ver) for loc, ver, txt in section_list if txt.strip()),
            (section_list[0][0], section_list[0][1]),
        )
        hdr_loc = header_location or first_nonempty[0]
        hdr_ver = header_source_version_id or first_nonempty[1]
    if not columns:
        raise AssistantToolError("Source does not contain a tabular header row.")
    group_col = group_by.strip()
    sort_col = sort_by.strip()
    if group_col:
        if group_col not in columns:
            raise AssistantToolError(f"group_by column {group_col!r} not found in table (available: {', '.join(columns)}).")
        if not aggregate_op:
            raise AssistantToolError("'group_by' requires 'aggregate_op' (count, sum, min, max, or avg).")
    if sort_col and sort_col not in columns:
        raise AssistantToolError(f"sort_by column {sort_col!r} not found in table (available: {', '.join(columns)}).")
    matched: list[tuple[dict[str, str], str, str]] = []
    filter_map = dict(filters or {})
    for col, cond in filter_map.items():
        if col not in columns:
            raise AssistantToolError(
                f"Filter column {col!r} not found in table (available: {', '.join(columns)})."
            )
        if isinstance(cond, Mapping):
            unknown = sorted(set(str(k) for k in cond.keys()) - _ALLOWED_FILTER_OPS)
            if unknown or not cond:
                raise AssistantToolError(
                    f"Unsupported numeric filter operator(s) for column {col!r}: {unknown or ['empty']}. Use 'min' and/or 'max'."
                )
    for row, row_loc, row_ver in all_rows:
        keep = True
        for col, cond in filter_map.items():
            cell = str(row.get(col, "")).strip()
            if isinstance(cond, Mapping):
                num = _parse_decimal(cell, col) if cell else None
                if num is None:
                    keep = False; break
                if "min" in cond and num < _parse_decimal(cond["min"], f"{col}.min"):
                    keep = False; break
                if "max" in cond and num > _parse_decimal(cond["max"], f"{col}.max"):
                    keep = False; break
            elif str(cond).strip().casefold() not in cell.casefold():
                keep = False; break
        if keep:
            cleaned = {k: str(v or "").strip() for k, v in row.items() if k is not None}
            matched.append((cleaned, row_loc, row_ver))
    if sort_col and matched:
        matched = _sort_table_rows(matched, sort_col, sort_order)
    first_loc, first_ver = section_list[0][0], section_list[0][1]
    receipt: CalculationReceipt | None = None
    group_rows_payload: list[dict[str, object]] = []
    if group_col:
        if len(matched) > MAX_CALC_INPUTS:
            raise AssistantToolError(
                f"Grouped aggregate over {len(matched)} matched rows exceeds auditable receipt limit ({MAX_CALC_INPUTS}); narrow filters."
            )
        buckets: dict[str, list[tuple[dict[str, str], str, str]]] = {}
        for item in matched:
            raw_key = item[0].get(group_col, "").strip()
            buckets.setdefault(raw_key, []).append(item)
        if len(buckets) > MAX_TABLE_GROUPS:
            raise AssistantToolError(
                f"Grouped query produced {len(buckets)} distinct groups, exceeding limit ({MAX_TABLE_GROUPS}); narrow filters."
            )
        blank_label = "(blank)"
        if "" in buckets:
            existing_labels = {k.casefold() for k in buckets if k != ""}
            if blank_label.casefold() in existing_labels:
                blank_label = "(empty)"
                suffix = 1
                while blank_label.casefold() in existing_labels:
                    suffix += 1
                    blank_label = f"(empty {suffix})"
        ordered_keys = sorted(buckets, key=lambda k: (k == "", k.casefold()))
        for idx, raw_key in enumerate(ordered_keys):
            g_rows = buckets[raw_key]
            display_label = blank_label if raw_key == "" else raw_key
            g_rid = _next_receipt_id(receipt_id, idx)
            g_val, g_rec = _compute_table_aggregate(
                document_id, source_name, g_rows, columns=columns,
                aggregate_op=aggregate_op, aggregate_column=aggregate_column,
                precision=precision, receipt_id=g_rid,
                default_loc=first_loc, default_ver=first_ver, group_label=display_label,
            )
            if receipt is None:
                receipt = g_rec
            if extra_receipts is not None:
                extra_receipts.append(g_rec)
            entry: dict[str, object] = {
                "group": display_label, "row_count": len(g_rows), "value": g_val,
                "receipt_id": g_rid, "calculation": asdict(g_rec),
            }
            if raw_key == "":
                entry["is_blank"] = True
            group_rows_payload.append(entry)
    elif aggregate_op:
        _, receipt = _compute_table_aggregate(
            document_id, source_name, matched, columns=columns,
            aggregate_op=aggregate_op, aggregate_column=aggregate_column,
            precision=precision, receipt_id=receipt_id, default_loc=first_loc, default_ver=first_ver,
        )
    primary_loc = matched[0][1] if matched else first_loc
    primary_ver = matched[0][2] if matched else first_ver
    matched_locations = list(dict.fromkeys(rloc for _, rloc, _ in matched))
    out_rows = [{**row, "_location": rloc, "_source_version_id": rver} for row, rloc, rver in matched[:limit]]
    payload: dict[str, object] = {
        "document_id": document_id, "source_name": source_name, "location": primary_loc,
        "source_version_id": primary_ver, "source_ref": source_ref_dict(document_id, source_name, primary_loc, primary_ver),
        "header_location": hdr_loc, "header_source_version_id": hdr_ver, "locations": matched_locations,
        "columns": columns, "total_rows": len(all_rows), "matched_rows": len(matched),
        "rows": out_rows, "truncated": len(matched) > limit,
    }
    if group_col:
        payload["grouped_by"] = group_col
        payload["groups"] = group_rows_payload
    if receipt is not None:
        payload["calculation"] = asdict(receipt)
    return payload, receipt


def _table_options(args: Mapping) -> dict:
    """Keep only effective query parameters. Display limits never bound the aggregate."""
    filters = args.get("filters", {})
    if not isinstance(filters, Mapping):
        raise AssistantToolError("Table filters must be an object.")
    return {
        "filters": {
            key: {op: str(value) for op, value in cond.items()} if isinstance(cond, Mapping) else str(cond)
            for key, cond in filters.items()
        },
        **{key: str(args.get(key, "")).strip() for key in
           ("aggregate_column", "aggregate_op", "group_by", "sort_by")},
        "sort_order": str(args.get("sort_order", "asc")).strip(),
        "precision": _int_arg(args, "precision", 6, minimum=0, maximum=12),
    }


def _table_queries(payload, receipt, group_receipts, options, sheet):
    if receipt is None:
        return
    groups = payload.get("groups", [{}])
    for rec, group in zip(group_receipts or [receipt], groups, strict=True):
        yield rec, {
            "sheet": sheet, "query": options, "first_receipt": receipt.receipt_id,
            "group": group.get("group", ""), "is_blank": group.get("is_blank", False),
        }


def _replay_table_batch(table, spans, inventory, originals):
    indices = table["spans"]
    if (type(indices) is not list or not 1 <= len(indices) <= 500
            or any(type(i) is not int or not 0 <= i < len(spans) for i in indices)):
        raise ValueError("Invalid table proof spans.")
    sources = [spans[i] for i in indices]
    doc_id = sources[0]["document_id"]
    row = next((r for r in inventory if r["document_id"] == doc_id), None)
    if not row or len(sources) != row["units"] or any(
        s["document_id"] != doc_id or s["chunk_id"] != f"chunk-{ordinal}"
        for ordinal, s in enumerate(sources, 1)
    ):
        raise ValueError("Table proof requires all original sections, in order.")
    locations = [s["location"] for s in sources]
    by_location = dict(zip(locations, indices, strict=True))
    if len(by_location) != len(indices):
        raise ValueError("Ambiguous table section.")
    first, sheet = table["first_receipt"], table["sheet"]
    if not re.fullmatch(r"calc-[1-9][0-9]*", first) or not isinstance(sheet, str):
        raise ValueError("Invalid table receipt or sheet.")
    options = _table_options(table["query"])
    kind = table_format(row["source_name"], row["media_type"])
    version = row["source_version_id"]
    if kind:
        cols, tagged, header = read_table_cells(
            originals[doc_id], row["original_sha256"], kind, locations, version, sheet,
        )
        source = dict(preparsed=(cols, tagged), source_version_id=version,
                      location=header, header_location=header)
    else:
        source = dict(sections=[(s["location"], version, s["excerpt"]) for s in sources], sheet=sheet)
    group_receipts = []
    payload, receipt = query_table_rows(
        doc_id, row["source_name"], receipt_id=first, extra_receipts=group_receipts, **options, **source,
    )
    for rec, query in _table_queries(payload, receipt, group_receipts, options, sheet):
        inputs = [
            dict(label=str(i), value=leaf.value, receipt_id="", spans=[by_location[leaf.source_refs[0].location]])
            for i, leaf in enumerate(rec.inputs)
        ]
        yield {
            "receipt_id": rec.receipt_id, "operation": rec.operation, "inputs": inputs, "result": rec.result,
            "unit": rec.unit, "precision": rec.precision, "table": {**query, "spans": indices},
        }


def replay_table_receipt(receipt, spans, inventory, originals, *, cache=None) -> str:
    """Replay an entire query once, consuming each expected group exactly once per proof."""
    key = receipt["receipt_id"]
    table = receipt.get("table")
    if not isinstance(table, dict):
        raise ValueError("Missing table query.")
    pending = {} if cache is None else cache
    if key not in pending:
        if cache is not None and (pending or key != table["first_receipt"]):
            raise ValueError("Missing or reordered table group.")
        for expected in _replay_table_batch(table, spans, inventory, originals):
            pending[expected["receipt_id"]] = expected
    if cache is not None and key != next(iter(pending), None):
        raise ValueError("Missing or reordered table group.")
    expected = pending.pop(key, None)
    if (receipt != expected or type(table["is_blank"]) is not bool
            or type(table["query"]["precision"]) is not int
            or any(type(i) is not int for i in table["spans"])
            or any(type(i) is not int for item in receipt["inputs"] for i in item["spans"])):
        raise ValueError("Table aggregate differs from the original rows.")
    return expected["result"]


def _extract_knowledge_doc_ids(entry: object) -> frozenset[str] | None:
    """Return all supporting document IDs declared on a knowledge entry, or None if unprovable."""
    if not isinstance(entry, Mapping):
        return None
    ids: set[str] = set()
    for key in ("source_document_ids", "document_ids"):
        raw = entry.get(key)
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            for item in raw:
                if isinstance(item, str) and item.strip():
                    ids.add(item.strip())
    raw_cites = entry.get("citations")
    if isinstance(raw_cites, Sequence) and not isinstance(raw_cites, (str, bytes)):
        for cite in raw_cites:
            if isinstance(cite, Mapping) and isinstance(cite.get("document_id"), str) and cite["document_id"].strip():
                ids.add(cite["document_id"].strip())
    return frozenset(ids) if ids else None


_KNOWLEDGE_PAGINATION_KEYS = frozenset({
    "offset", "limit", "has_more", "next_offset", "notes_total", "notes_omitted", "notes_has_more",
    "case_theory_total", "case_theory_omitted", "case_theory_has_more",
    "timeline_total", "timeline_omitted", "timeline_has_more",
    "entities_total", "entities_omitted", "entities_has_more",
    "assertions_total", "assertions_omitted", "assertions_has_more",
})


def _validate_scoped_knowledge(payload: Mapping[str, object], allowed_ids: frozenset[str]) -> dict[str, object]:
    """Fail closed if any returned case-knowledge item lacks complete in-scope document support."""
    validated: dict[str, object] = {}
    for key, value in payload.items():
        if key in _KNOWLEDGE_PAGINATION_KEYS and (value is None or isinstance(value, (bool, int))):
            validated[key] = value
            continue
        if value is None or value == "" or value == [] or value == ():
            validated[key] = value
            continue
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            for entry in value:
                doc_ids = _extract_knowledge_doc_ids(entry)
                if not doc_ids or not doc_ids.issubset(allowed_ids):
                    raise AssistantAccessError("Case knowledge entry is outside the authorized document scope.")
            validated[key] = list(value)
        elif isinstance(value, Mapping):
            doc_ids = _extract_knowledge_doc_ids(value)
            if not doc_ids or not doc_ids.issubset(allowed_ids):
                raise AssistantAccessError("Case knowledge entry is outside the authorized document scope.")
            validated[key] = dict(value)
        else:
            raise AssistantAccessError("Unscoped case knowledge cannot be returned under a document-restricted runtime.")
    return validated


_BATES_TOKEN_RE = re.compile(r"([A-Za-z][A-Za-z0-9 _-]*?)?(\d{1,18})\Z")
_BATES_EXPLICIT_RANGE_SPLIT = re.compile(r"(?:\s+-\s+|\s*(?:\u2013|\u2014|\.\.|\bto\b|\bthrough\b)\s*)", re.IGNORECASE)
_BATES_PREFIX_LABEL = re.compile(r"^(?:bates|team\s*id)\s*:\s*", re.IGNORECASE)


def parse_bates_token(raw: str) -> tuple[str, int, int] | None:
    """Parse one Bates/identifier token into (normalized_prefix, numeric_value, digit_width)."""
    cleaned = _BATES_PREFIX_LABEL.sub("", str(raw or "").strip()).strip()
    if not cleaned:
        return None
    matched = _BATES_TOKEN_RE.fullmatch(cleaned)
    if matched is None:
        return None
    prefix, digits = (matched.group(1) or "").casefold(), matched.group(2)
    return prefix, int(digits), len(digits)


def parse_bates_query(raw: str) -> tuple[str, str]:
    """Parse a single Bates label or range into (start_label, end_label); fail closed on reversed/mixed ranges."""
    cleaned = _BATES_PREFIX_LABEL.sub("", str(raw or "").strip()).strip()
    if not cleaned:
        raise AssistantToolError("bates must be a non-empty Bates label or range.")
    parts = _BATES_EXPLICIT_RANGE_SPLIT.split(cleaned)
    if len(parts) > 2:
        raise AssistantToolError("bates range must contain at most two endpoints.")
    if len(parts) == 2:
        left = _BATES_PREFIX_LABEL.sub("", parts[0].strip()).strip()
        right = _BATES_PREFIX_LABEL.sub("", parts[1].strip()).strip()
        if not left or not right:
            raise AssistantToolError("bates range requires non-empty start and end labels.")
        p_left, p_right = parse_bates_token(left), parse_bates_token(right)
        if p_left is None or p_right is None:
            raise AssistantToolError("bates range endpoints must end in digits with matching prefixes.")
        if p_left[0] != p_right[0]:
            raise AssistantToolError("Bates range endpoints must share the same prefix.")
        if p_left[1] > p_right[1]:
            raise AssistantToolError("Reversed Bates range: start exceeds end.")
        return left, right
    # Treat an unspaced hyphen as a range only when both sides share the same Bates prefix
    # (e.g. DEF-0001-DEF-0003); hyphenated single identifiers like CASE1-DOC0002 remain intact.
    for idx, ch in enumerate(cleaned):
        if ch != "-":
            continue
        left = _BATES_PREFIX_LABEL.sub("", cleaned[:idx].strip()).strip()
        right = _BATES_PREFIX_LABEL.sub("", cleaned[idx + 1 :].strip()).strip()
        p_left, p_right = parse_bates_token(left), parse_bates_token(right)
        if p_left is not None and p_right is not None and p_left[0] == p_right[0]:
            if p_left[1] > p_right[1]:
                raise AssistantToolError("Reversed Bates range: start exceeds end.")
            return left, right
    return cleaned, cleaned


def match_bates_span(
    doc_bates: str, query_start: str, query_end: str
) -> tuple[bool, int | None, int | None, int | None]:
    """Check whether a document's Bates/Team ID overlaps [query_start, query_end].

    Returns (matched, mapped_start_page, mapped_end_page, expected_span_pages).
    Page offsets are returned only for produced Bates series (never Team IDs).
    """
    raw = str(doc_bates or "").strip()
    if not raw:
        return False, None, None, None
    is_team_id = raw.casefold().startswith("team id:")
    stripped = _BATES_PREFIX_LABEL.sub("", raw).strip()
    try:
        doc_begin, doc_end = parse_bates_query(stripped)
    except AssistantToolError:
        doc_begin, doc_end = stripped, stripped
    q_single = query_start.casefold() == query_end.casefold()
    if is_team_id:
        if q_single and stripped.casefold() == query_start.casefold():
            return True, None, None, None
        return False, None, None, None
    d_s, d_e = parse_bates_token(doc_begin), parse_bates_token(doc_end)
    q_s, q_e = parse_bates_token(query_start), parse_bates_token(query_end)
    if d_s and d_e and q_s and q_e and d_s[0] == d_e[0] == q_s[0] == q_e[0] and d_s[1] <= d_e[1] and q_s[1] <= q_e[1]:
        if d_s[1] <= q_e[1] and q_s[1] <= d_e[1]:
            mapped_start = max(q_s[1], d_s[1]) - d_s[1] + 1
            mapped_end = min(q_e[1], d_e[1]) - d_s[1] + 1
            span_len = d_e[1] - d_s[1] + 1
            return True, mapped_start, mapped_end, span_len
        return False, None, None, None
    if q_single and query_start.casefold() in {doc_begin.casefold(), doc_end.casefold(), stripped.casefold()}:
        return True, None, None, None
    return False, None, None, None


class MatterToolRuntime:
    """Authorize, bound, invoke, and record read-only Case Assistant tool calls."""

    def __init__(self, matter_id: str, actor_id: str, backend: MatterToolBackend, *,
                 allowed_document_ids: frozenset[str] | None = None, max_calls: int = 40, max_read_chars: int = 24_000) -> None:
        self.matter_id, self.actor_id, self.backend = matter_id, actor_id, backend
        self.allowed_document_ids = allowed_document_ids
        self.max_calls, self.max_read_chars = max(1, int(max_calls)), max(1_000, int(max_read_chars))
        self._trace: list[ToolCallRecord] = []
        self._receipts: dict[str, CalculationReceipt] = {}
        self._ledger_queries: list[dict[str, object]] = []
        self._table_queries: dict[str, tuple[dict, tuple[SourceRef, ...]]] = {}
        self._production_queries: dict[str, dict] = {}
        self._visual_digests: dict[SourceRef, str] = {}
        self._cited: dict[tuple[str, str, str], SourceRef] = {}
        self._inspected: dict[tuple[str, str, str], SourceRef] = {}

    def production_query(self, receipt_id: str) -> dict | None:
        return deepcopy(self._production_queries.get(receipt_id))

    def table_query(self, receipt_id: str) -> tuple[dict, tuple[SourceRef, ...]] | None:
        """Return the full table scope, including headers and unmatched sections."""
        return deepcopy(self._table_queries.get(receipt_id))

    @property
    def ledger_queries(self) -> list[dict[str, object]]:
        return deepcopy(self._ledger_queries)

    @property
    def ledger_gaps(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(gap for query in self._ledger_queries for gap in query["gaps"]))

    @property
    def trace(self) -> tuple[ToolCallRecord, ...]: return tuple(self._trace)
    @property
    def receipts(self) -> Mapping[str, CalculationReceipt]: return dict(self._receipts)
    @property
    def cited_refs(self) -> tuple[SourceRef, ...]: return tuple(self._cited.values())
    @property
    def inspected_refs(self) -> tuple[SourceRef, ...]: return tuple(self._inspected.values())

    def _record_refs(self, refs: Sequence[SourceRef], *, inspected: bool) -> tuple[SourceRef, ...]:
        unique: list[SourceRef] = []
        for ref in refs:
            key = (ref.document_id, ref.location, ref.source_version_id)
            self._cited.setdefault(key, ref)
            if inspected:
                self._inspected.setdefault(key, ref)
            if ref not in unique:
                unique.append(ref)
        return tuple(unique)

    def invoke(self, tool_name: str, arguments: Mapping[str, object] | None = None, *, call_id: str = "") -> dict[str, object]:
        started = time.monotonic()
        if arguments is not None and not isinstance(arguments, Mapping):
            raise AssistantToolError("Tool arguments must be an object.")
        frozen_args = _freeze_value(arguments or {})
        cid = call_id or f"call-{len(self._trace) + 1}"
        if len(self._trace) >= self.max_calls:
            raise AssistantToolError("Assistant tool call budget reached.")
        if not self.backend.authorize(self.matter_id, self.actor_id):
            self._trace.append(ToolCallRecord(cid, tool_name, frozen_args, "denied", 0, error="Matter access denied."))
            raise AssistantAccessError("Matter access denied.")
        if tool_name not in ALLOWED_TOOLS:
            self._trace.append(ToolCallRecord(cid, tool_name, frozen_args, "error", 0, error="Unsupported tool."))
            raise AssistantToolError(f"Unsupported assistant tool: {tool_name!r}.")
        try:
            payload, refs, receipt = self._dispatch(tool_name, frozen_args)
        except (AssistantAccessError, AssistantToolError) as exc:
            self._trace.append(ToolCallRecord(cid, tool_name, frozen_args, "error", round((time.monotonic() - started) * 1_000), error=str(exc)))
            raise
        self._trace.append(ToolCallRecord(cid, tool_name, frozen_args, "ok", round((time.monotonic() - started) * 1_000),
                                          self._record_refs(refs, inspected=(tool_name != "calculate")), receipt))
        return payload

    def _check_doc_scope(self, document_id: str) -> str:
        doc_id = str(document_id or "").strip()
        if not doc_id:
            raise AssistantToolError("document_id is required.")
        if self.allowed_document_ids is not None and doc_id not in self.allowed_document_ids:
            raise AssistantAccessError("Requested source is outside the authorized scope.")
        return doc_id

    @staticmethod
    def _parse_seconds_arg(args: Mapping[str, object], key: str, default: float | None) -> float | None:
        if key not in args:
            return default
        raw = args.get(key)
        if raw is None:
            if default is None:
                return None
            raise AssistantToolError(f"'{key}' must be a finite non-negative number.")
        if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
            raise AssistantToolError(f"'{key}' must be a finite non-negative number.")
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise AssistantToolError(f"'{key}' must be a finite non-negative number.") from exc
        if not math.isfinite(value) or value < 0:
            raise AssistantToolError(f"'{key}' must be a finite non-negative number.")
        return value

    def _parse_document_ids_filter(self, args: Mapping[str, object]) -> frozenset[str] | None:
        if "document_ids" not in args or args.get("document_ids") is None:
            return self.allowed_document_ids
        requested = args.get("document_ids")
        if not isinstance(requested, (list, tuple)):
            raise AssistantToolError("'document_ids' must be an array of non-empty document ID strings.")
        cleaned: list[str] = []
        for item in requested:
            if not isinstance(item, str) or not item.strip():
                raise AssistantToolError("'document_ids' entries must be non-empty strings.")
            cleaned.append(item.strip())
        req_set = frozenset(cleaned)
        return req_set if self.allowed_document_ids is None else (self.allowed_document_ids & req_set)

    def _resolve_bates_matches(
        self, bates_raw: str, *,
        kind: str = "", status: str = "", query: str = "",
    ) -> tuple[list[tuple[SourceSummary, int | None, int | None, int | None]], str, str]:
        q_start, q_end = parse_bates_query(bates_raw)
        if self.allowed_document_ids is not None and not self.allowed_document_ids:
            return [], q_start, q_end
        matches: list[tuple[SourceSummary, int | None, int | None, int | None]] = []
        seen_ids: set[str] = set()
        backend_query = query.strip() or bates_raw.strip()
        cur = 0
        while True:
            page_items, total = self.backend.list_sources(
                self.matter_id, query=backend_query, kind=kind, status=status,
                offset=cur, limit=MAX_LIST_LIMIT, document_ids=self.allowed_document_ids,
            )
            if not page_items:
                break
            for row in page_items:
                if row.document_id in seen_ids:
                    continue
                if self.allowed_document_ids is not None and row.document_id not in self.allowed_document_ids:
                    continue
                seen_ids.add(row.document_id)
                hit, m_start, m_end, span_len = match_bates_span(row.bates, q_start, q_end)
                if hit:
                    matches.append((row, m_start, m_end, span_len))
            cur += len(page_items)
            if cur >= total or len(page_items) < MAX_LIST_LIMIT:
                break
        return matches, q_start, q_end

    def _review_tool(self, name, args):
        handler = getattr(self.backend, "trial_analysis", None)
        if not callable(handler) or set(args) - _TRIAL_TOOLS[name]:
            raise AssistantToolError("Unsupported trial review request.")
        for key, size in (("theory", 2000), ("witness", 240)):
            if key in args and (type(args[key]) is not str or len(args[key]) > size):
                raise AssistantToolError("Invalid review question or witness name.")
        scope = self._parse_document_ids_filter(args)
        if name == "inspect_artifact":
            scope = frozenset([self._check_doc_scope(args.get("document_id", ""))])
        elif args.get("document_ids") is not None:
            for doc in args["document_ids"]:
                self._check_doc_scope(doc)
        elif name in {"solve_movement", "reconcile_flows"}:
            raise AssistantToolError("Select the original document IDs.")
        try:
            result = handler(self.matter_id, name, document_ids=scope,
                             theory=args.get("theory", ""), witness=args.get("witness", ""))
            refs = [SourceRef(**row) for row in result.get("source_refs", [])]
            for ref in refs:
                self._check_doc_scope(ref.document_id)
                if scope is not None and ref.document_id not in scope:
                    raise AssistantAccessError("Source outside the review selection.")
            if not self.backend.authorize(self.matter_id, self.actor_id):
                raise AssistantAccessError("Matter access denied.")
            return result, refs, None
        except AssistantToolError:
            raise
        except PermissionError as exc:
            raise AssistantAccessError("Matter access denied.") from exc
        except (ValueError, KeyError, OSError) as exc:
            raise AssistantToolError("The selection or its originals changed. Review the sources.") from exc

    def _dispatch(self, tool_name: str, args: Mapping[str, object]):
        if tool_name in _TRIAL_TOOLS:
            return self._review_tool(tool_name, args)
        if tool_name == "list_sources":
            offset, limit = _int_arg(args, "offset", 0, minimum=0), _int_arg(args, "limit", 50, minimum=1, maximum=MAX_LIST_LIMIT)
            if self.allowed_document_ids is not None and not self.allowed_document_ids:
                return ({"total": 0, "offset": offset, "limit": limit, "sources": [],
                         "unavailable_count": 0, "unavailable_sources": []}, (), None)
            raw_bates = str(args.get("bates", "")).strip()
            if raw_bates:
                matched, _qs, _qe = self._resolve_bates_matches(
                    raw_bates, kind=str(args.get("kind", "")),
                    status=str(args.get("status", "")), query=str(args.get("query", "")),
                )
                all_items = [row for row, _ms, _me, _sl in matched]
                total = len(all_items)
                items = all_items[offset:offset + limit]
            else:
                items, total = self.backend.list_sources(
                    self.matter_id, query=str(args.get("query", "")), kind=str(args.get("kind", "")),
                    status=str(args.get("status", "")), offset=offset, limit=limit,
                    document_ids=self.allowed_document_ids)
            unavail, unavail_total = self.backend.list_sources(
                self.matter_id, status="failed", offset=0, limit=25,
                document_ids=self.allowed_document_ids)
            if self.allowed_document_ids is not None:
                items = [row for row in items if row.document_id in self.allowed_document_ids]
                unavail = [row for row in unavail if row.document_id in self.allowed_document_ids]
                total = min(total, len(self.allowed_document_ids))
                unavail_total = min(unavail_total, len(self.allowed_document_ids))
            return ({"total": total, "offset": offset, "limit": limit, "sources": [asdict(r) for r in items],
                     "unavailable_count": unavail_total, "unavailable_sources": [asdict(r) for r in unavail]}, (), None)
        if tool_name == "search_discovery":
            query, mode = str(args.get("query", "")).strip(), str(args.get("mode", "hybrid")).strip()
            if not query or mode not in {"hybrid", "exact"}:
                raise AssistantToolError("search_discovery requires non-empty query and mode 'hybrid' or 'exact'.")
            case_sensitive = args.get("case_sensitive", False)
            if type(case_sensitive) is not bool or (case_sensitive and mode != "exact"):
                raise AssistantToolError("case_sensitive must be a Boolean and requires exact search when enabled.")
            options = {}
            if case_sensitive:
                if "case_sensitive" not in inspect.signature(self.backend.search_discovery).parameters:
                    raise AssistantToolError("This search backend does not support case_sensitive queries.")
                options["case_sensitive"] = True
            offset = _int_arg(args, "offset", 0, minimum=0)
            limit = _int_arg(args, "limit", 20, minimum=1, maximum=MAX_SEARCH_LIMIT)
            scope = self._parse_document_ids_filter(args)
            if scope is not None and not scope:
                return ({"query": query, "mode": mode, "offset": offset, "limit": limit, "count": 0,
                         "total_matches": 0, "has_more": False, "next_offset": None, "truncated": False,
                         "case_sensitive": case_sensitive, "coverage_gaps": [],
                         "excluded_unavailable_count": 0, "hits": []}, (), None)
            raw_search = self.backend.search_discovery(
                self.matter_id, query, mode=mode, limit=limit, offset=offset, document_ids=scope, **options)
            gaps = []
            if isinstance(raw_search, SearchResponse):
                hits = tuple(raw_search.hits)
                total_matches = raw_search.total_matches
                has_more = raw_search.has_more
                excluded_unavailable = raw_search.excluded_unavailable_count
                gaps = [{"document_id": key, "reason": reason} for key, reason in raw_search.coverage_gaps
                        if scope is None or key in scope]
            else:
                hits = tuple(raw_search)
                total_matches = offset + len(hits)
                has_more = False
                excluded_unavailable = 0
            if scope is not None:
                hits = tuple(h for h in hits if h.document_id in scope)
            next_offset = offset + len(hits) if has_more else None
            refs = [SourceRef(h.document_id, h.source_name, h.location, h.source_version_id, h.excerpt_digest)
                    for h in hits if not h.document_anchor_only]
            return ({"query": query, "mode": mode, "offset": offset, "limit": limit, "count": len(hits),
                     "total_matches": total_matches, "has_more": has_more, "next_offset": next_offset,
                     "truncated": has_more, "excluded_unavailable_count": excluded_unavailable,
                     "coverage_gaps": gaps, "case_sensitive": case_sensitive,
                     "hits": [{**asdict(h), "excerpt": h.excerpt[:MAX_EXCERPT_CHARS], "truncated": len(h.excerpt) > MAX_EXCERPT_CHARS} for h in hits]},
                    refs, None)
        if tool_name == "read_source":
            raw_doc_id = str(args.get("document_id", "")).strip()
            raw_bates = str(args.get("bates", "")).strip()
            attachment = str(args.get("attachment") or "").strip()
            if not raw_doc_id and not raw_bates:
                raise AssistantToolError("read_source requires document_id or bates.")
            explicit_pages = args.get("start_page") is not None or args.get("end_page") is not None
            start_page = _int_arg(args, "start_page", 1, minimum=1)
            end_page = None if args.get("end_page") is None else _int_arg(args, "end_page", start_page, minimum=start_page)
            char_offset = _int_arg(args, "char_offset", 0, minimum=0)
            read_kwargs: dict[str, object] = {}
            if attachment:
                if "attachment" not in inspect.signature(self.backend.read_source).parameters:
                    raise AssistantToolError("Attachment inspection is not supported by this backend.")
                read_kwargs["attachment"] = attachment
            bates_extra: dict[str, object] = {}
            if raw_bates:
                matches, q_start, q_end = self._resolve_bates_matches(raw_bates)
                if raw_doc_id:
                    scoped_doc_id = self._check_doc_scope(raw_doc_id)
                    if not matches:
                        raise AssistantAccessError("No authorized source matched that Bates label or range in this matter.")
                    matches = [entry for entry in matches if entry[0].document_id == scoped_doc_id]
                    if not matches:
                        raise AssistantToolError("Provided document_id does not match the source resolved for bates.")
                elif not matches:
                    raise AssistantAccessError("No authorized source matched that Bates label or range in this matter.")
                if len(matches) > 1:
                    preview = ", ".join(f"{r.document_id} ({r.source_name}: {r.bates})" for r, _ms, _me, _sl in matches[:10])
                    raise AssistantToolError(
                        f"Bates query {raw_bates!r} matched multiple sources ({preview}); specify document_id or a single-document Bates label."
                    )
                matched_row, mapped_start, mapped_end, span_len = matches[0]
                document_id = self._check_doc_scope(matched_row.document_id)
                doc_stripped = _BATES_PREFIX_LABEL.sub("", str(matched_row.bates or "").strip()).strip()
                try:
                    doc_begin, doc_end = parse_bates_query(doc_stripped)
                except AssistantToolError:
                    doc_begin, doc_end = doc_stripped, doc_stripped
                d_s, d_e = parse_bates_token(doc_begin), parse_bates_token(doc_end)
                q_s, q_e = parse_bates_token(q_start), parse_bates_token(q_end)
                if (
                    not matched_row.bates.strip().casefold().startswith("team id:")
                    and d_s and d_e and q_s and q_e
                    and d_s[0] == d_e[0] == q_s[0] == q_e[0]
                    and (q_s[1] < d_s[1] or q_e[1] > d_e[1])
                ):
                    raise AssistantToolError(
                        f"Requested Bates range {q_start}\u2013{q_end} extends beyond document {document_id} "
                        f"({matched_row.bates}); narrow bates to the covered span or use list_sources(bates=...) to inspect coverage."
                    )
                bates_extra["requested_bates"] = raw_bates
                bates_extra["resolved_bates"] = matched_row.bates
                if explicit_pages or attachment:
                    bates_extra["bates_page_mapping"] = "explicit_pages"
                    result = self.backend.read_source(self.matter_id, document_id, start_page=start_page, end_page=end_page, **read_kwargs)
                elif (
                    mapped_start is not None and mapped_end is not None and span_len is not None
                    and matched_row.page_count == span_len and 1 <= mapped_start <= mapped_end <= span_len
                ):
                    result = self.backend.read_source(self.matter_id, document_id, start_page=mapped_start, end_page=mapped_end, **read_kwargs)
                    if result is not None and result.total_pages == span_len:
                        bates_extra["bates_page_mapping"] = "exact_page_range"
                    elif result is not None:
                        result = self.backend.read_source(self.matter_id, document_id, start_page=1, end_page=None, **read_kwargs)
                        bates_extra["bates_page_mapping"] = "document_level"
                        bates_extra["bates_note"] = (
                            f"Returned full document because produced Bates span ({span_len} labels) "
                            f"does not match total_pages ({result.total_pages if result else 0})."
                        )
                else:
                    result = self.backend.read_source(self.matter_id, document_id, start_page=1, end_page=None, **read_kwargs)
                    bates_extra["bates_page_mapping"] = "document_level"
                    if matched_row.bates.strip().casefold().startswith("team id:"):
                        bates_extra["bates_note"] = "Resolved by document-level Team ID."
                    else:
                        bates_extra["bates_note"] = (
                            f"Returned full document because produced Bates span ({span_len or 'unbounded'}) "
                            f"could not be mapped 1-to-1 to total_pages ({result.total_pages if result else 0})."
                        )
            else:
                document_id = self._check_doc_scope(raw_doc_id)
                result = self.backend.read_source(self.matter_id, document_id, start_page=start_page, end_page=end_page, **read_kwargs)
            if result is None:
                raise AssistantAccessError("Source not found in this matter.")
            skip_left, remaining, omitted, emitted, pages, refs = char_offset, self.max_read_chars, 0, 0, [], []
            for page in result.pages:
                text = page.text
                if skip_left > 0 and skip_left >= len(text):
                    skip_left -= len(text)
                    continue
                sliced = text[skip_left:]
                page_start_offset = skip_left
                skip_left = 0
                if remaining <= 0:
                    omitted += len(sliced)
                    continue
                chunk = sliced[:remaining]
                omitted += len(sliced) - len(chunk)
                remaining -= len(chunk)
                emitted += len(chunk)
                pages.append({**asdict(page), "text": chunk, "char_offset": page_start_offset, "total_chars": len(text),
                              "source_ref": source_ref_dict(result.document_id, result.source_name, page.location, page.source_version_id)})
                refs.append(SourceRef(result.document_id, result.source_name, page.location, page.source_version_id, page.excerpt_digest))
            truncated = result.truncated or omitted > 0
            next_char_offset = char_offset + emitted if omitted > 0 else None
            return ({"document_id": result.document_id, "source_name": result.source_name, "total_pages": result.total_pages,
                     "char_offset": char_offset, "next_char_offset": next_char_offset,
                     "pages": pages, "truncated": truncated, "omitted_chars": omitted, **bates_extra}, refs, None)
        if tool_name == "get_case_knowledge":
            section = str(args.get("section", "all")).strip()
            if section not in ALLOWED_KNOWLEDGE_SECTIONS:
                raise AssistantToolError(f"Unsupported case knowledge section: {section!r}.")
            offset = _int_arg(args, "offset", 0, minimum=0)
            limit = _int_arg(args, "limit", 50, minimum=1, maximum=100)
            kwargs: dict[str, object] = {"section": section, "limit": limit, "document_ids": self.allowed_document_ids}
            if "offset" in inspect.signature(self.backend.get_case_knowledge).parameters:
                kwargs["offset"] = offset
            elif offset > 0:
                raise AssistantToolError("Case knowledge pagination offset is not supported by this backend.")
            raw_knowledge = dict(self.backend.get_case_knowledge(self.matter_id, **kwargs))
            if self.allowed_document_ids is not None:
                raw_knowledge = _validate_scoped_knowledge(raw_knowledge, self.allowed_document_ids)
            return raw_knowledge, (), None
        if tool_name == "reconcile_ledger":
            payload, refs, receipts, query = reconcile_ledger(
                self.backend, self.matter_id, self.actor_id, args, self.allowed_document_ids,
                first_receipt=len(self._receipts) + 1,
            )
            payload["visual_observations"] = [
                {"source_ref": asdict(ref), "image_sha256": self._visual_digests[ref],
                 "basis": "Matched inspected image to extracted text. Verify recognition against the original."}
                for ref in refs if ref in self._visual_digests
            ]
            self._ledger_queries.append(deepcopy(query))
            self._receipts.update((rec.receipt_id, rec) for rec in receipts)
            return payload, refs, receipts[-1] if receipts else None
        if tool_name == "query_table":
            document_id = self._check_doc_scope(str(args.get("document_id", "")))
            limit = _int_arg(args, "limit", 50, minimum=1, maximum=MAX_LIST_LIMIT)
            options = _table_options(args)
            sheet = str(args.get("sheet", "")).strip()
            receipt_id = f"calc-{len(self._receipts) + 1}"
            group_receipts: list[CalculationReceipt] = []
            structured_handler = getattr(self.backend, "read_structured_table", None)
            structured = (
                structured_handler(self.matter_id, document_id, sheet=sheet)
                if callable(structured_handler) else None
            )
            if structured is not None:
                if len(structured) == 5:
                    source_name, columns, tagged_rows, refs, header_loc = structured
                else:
                    source_name, columns, tagged_rows, refs = structured
                    header_loc = refs[0].location if refs else "Page 1"
                first_ver = refs[0].source_version_id if refs else ""
                payload, receipt = query_table_rows(
                    document_id, source_name, **options,
                    limit=limit, source_version_id=first_ver, location=header_loc,
                    header_location=header_loc, header_source_version_id=first_ver,
                    receipt_id=receipt_id, preparsed=(columns, tagged_rows),
                    extra_receipts=group_receipts,
                )
            else:
                result = self.backend.read_source(self.matter_id, document_id, start_page=1, end_page=None)
                if result is None or not result.pages:
                    raise AssistantAccessError("Table source not found in this matter.")
                if result.total_pages > 500 or result.truncated or len(result.pages) < result.total_pages:
                    raise AssistantToolError("Table source exceeds complete-aggregation coverage bounds.")
                sections = [(p.location, p.source_version_id, p.text) for p in result.pages]
                payload, receipt = query_table_rows(
                    result.document_id, result.source_name, **options,
                    limit=limit, receipt_id=receipt_id, sections=sections, sheet=sheet,
                    extra_receipts=group_receipts,
                )
                refs = [SourceRef(result.document_id, result.source_name, p.location, p.source_version_id, p.excerpt_digest) for p in result.pages]
            for rec, query in _table_queries(payload, receipt, group_receipts, options, sheet):
                self._receipts[rec.receipt_id] = rec
                self._table_queries[rec.receipt_id] = query, tuple(refs)
            return payload, refs, receipt
        if tool_name == "read_email_thread":
            document_id = self._check_doc_scope(str(args.get("document_id", "")))
            offset = None if "offset" not in args or args.get("offset") is None else _int_arg(args, "offset", 0, minimum=0)
            limit = _int_arg(args, "limit", 25, minimum=1, maximum=50)
            handler = getattr(self.backend, "read_email_thread", None)
            if not callable(handler):
                raise AssistantToolError("Email thread traversal is not supported by this backend.")
            data = handler(
                self.matter_id, document_id, limit=limit, offset=offset,
                allowed_document_ids=self.allowed_document_ids,
            )
            if data is None:
                raise AssistantAccessError("Email source not found in this matter.")
            refs: list[SourceRef] = []
            for m in data.get("messages", ()):
                if not isinstance(m, Mapping):
                    continue
                spans = m.get("body_spans")
                if isinstance(spans, Sequence) and not isinstance(spans, (str, bytes)) and spans:
                    for span in spans:
                        if isinstance(span, Mapping):
                            refs.append(SourceRef(
                                m["document_id"], m["source_name"], str(span["location"]),
                                str(span.get("source_version_id") or m.get("source_version_id", "")),
                                str(span.get("excerpt_digest", "")),
                            ))
                else:
                    refs.append(SourceRef(m["document_id"], m["source_name"], m["location"], m.get("source_version_id", "")))
                hspan = m.get("header_span")
                if isinstance(hspan, Mapping) and hspan.get("location"):
                    refs.append(SourceRef(m["document_id"], m["source_name"], str(hspan["location"]), str(hspan.get("source_version_id") or m.get("source_version_id", "")), str(hspan.get("excerpt_digest", ""))))
            return dict(data), refs, None
        if tool_name == "read_transcript_window":
            document_id = self._check_doc_scope(str(args.get("document_id", "")))
            start_s = self._parse_seconds_arg(args, "start_seconds", 0.0)
            end_s = self._parse_seconds_arg(args, "end_seconds", None)
            assert start_s is not None
            if end_s is not None and end_s < start_s:
                raise AssistantToolError("start_seconds must be >= 0 and end_seconds >= start_seconds.")
            offset = _int_arg(args, "offset", 0, minimum=0)
            limit = _int_arg(args, "limit", 50, minimum=1, maximum=MAX_LIST_LIMIT)
            handler = getattr(self.backend, "read_transcript_window", None)
            if not callable(handler):
                raise AssistantToolError("Transcript window reading is not supported by this backend.")
            kwargs: dict[str, object] = {"start_seconds": start_s, "end_seconds": end_s, "limit": limit}
            if "offset" in inspect.signature(handler).parameters:
                kwargs["offset"] = offset
            elif offset > 0:
                raise AssistantToolError("Transcript window offset pagination is not supported by this backend.")
            data = handler(self.matter_id, document_id, **kwargs)
            if data is None:
                raise AssistantAccessError("Transcript source not found in this matter.")
            refs = []
            for c in data.get("cues", ()):
                if not isinstance(c, Mapping):
                    continue
                ver = str(c.get("source_version_id", ""))
                refs.append(SourceRef(data["document_id"], data["source_name"], str(c["location"]), ver))
                for extra_loc in c.get("continuation_locations") or ():
                    if isinstance(extra_loc, str) and extra_loc:
                        refs.append(SourceRef(data["document_id"], data["source_name"], extra_loc, ver))
            return dict(data), refs, None
        if tool_name == "inspect_production":
            raw_load = args.get("load_file_document_id", "")
            if raw_load is None:
                raw_load = ""
            if not isinstance(raw_load, str) or len(raw_load) > 128:
                raise AssistantToolError("'load_file_document_id' must be a string up to 128 characters.")
            load_doc_id = raw_load.strip()
            if load_doc_id:
                load_doc_id = self._check_doc_scope(load_doc_id)
            include_gaps = args.get("include_gaps", True)
            if type(include_gaps) is not bool:
                raise AssistantToolError("'include_gaps' must be a boolean.")
            handler = getattr(self.backend, "inspect_production", None)
            if not callable(handler):
                raise AssistantToolError("Production inspection is not supported by this backend.")
            data = dict(handler(
                self.matter_id, load_file_document_id=load_doc_id,
                include_gaps=include_gaps, document_ids=self.allowed_document_ids,
            ))
            raw_refs = list(data.get("source_refs") or ())
            for fact in (data.get("bates_gaps") or {}).get("facts") or ():
                if isinstance(fact, Mapping):
                    raw_refs.extend(fact.get("source_refs") or ())
            def _to_sr(r: Mapping[str, object]) -> SourceRef:
                return SourceRef(
                    str(r["document_id"]), str(r.get("source_name") or ""),
                    str(r.get("location") or "Production summary"),
                    str(r.get("source_version_id") or ""), str(r.get("excerpt_digest") or ""),
                )
            refs, seen_keys = [], set()
            for r in raw_refs:
                if not isinstance(r, Mapping) or not r.get("document_id"):
                    continue
                ref = _to_sr(r)
                key = (ref.document_id, ref.location, ref.source_version_id, ref.excerpt_digest)
                if key not in seen_keys:
                    seen_keys.add(key)
                    refs.append(ref)
            receipt_id = f"calc-{len(self._receipts) + 1}"
            ref_tuple = tuple(refs[:10])
            calc_inputs = [
                CalculationInput("total_sources", str(int(data.get("total_sources") or 0)), ref_tuple),
                CalculationInput("recorded_pdf_pages", str(int(data.get("recorded_pdf_pages") or 0)), ref_tuple),
                CalculationInput("unavailable_count", str(int(data.get("unavailable_count") or 0)), ref_tuple),
            ]
            for media, count in (data.get("counts_by_media_type") or {}).items():
                calc_inputs.append(CalculationInput(f"media:{media}", str(int(count)), ref_tuple))
            gaps_block = data.get("bates_gaps") or {}
            if "production" in gaps_block:
                binding = gaps_block.pop("production")
                if (not gaps_block["computed"] or binding["document_id"] != gaps_block["load_file_document_id"]
                        or self.allowed_document_ids is not None):
                    raise AssistantAccessError("Unverified production scope.")
                self._production_queries[receipt_id] = deepcopy(binding)
                gaps_block.update(families=binding["families"], family_gaps=binding["gaps"])
            load_file_ref = gaps_block.get("load_file_ref")
            bates_refs = ref_tuple
            if isinstance(load_file_ref, Mapping) and load_file_ref.get("document_id"):
                lf_sr = _to_sr(load_file_ref)
                bates_refs = (lf_sr, *(r for r in ref_tuple if r.document_id != lf_sr.document_id))[:10]
            for key, count in (gaps_block.get("counts") or {}).items():
                calc_inputs.append(CalculationInput(f"bates_{key}", str(int(count)), bates_refs))
            for idx, fact in enumerate(gaps_block.get("facts") or ()):
                if isinstance(fact, Mapping) and fact.get("text"):
                    f_srs = tuple(_to_sr(r) for r in (fact.get("source_refs") or ()) if isinstance(r, Mapping) and r.get("document_id"))
                    calc_inputs.append(CalculationInput(f"bates_fact:{idx + 1}", str(fact["text"]), f_srs or bates_refs))
            receipt = CalculationReceipt(
                receipt_id, "production_summary",
                f"production_summary(sources={data.get('total_sources', 0)}, pdf_pages={data.get('recorded_pdf_pages', 0)})",
                str(int(data.get("total_sources") or 0)), "sources", tuple(calc_inputs),
            )
            self._receipts[receipt_id] = receipt
            data["calculation"] = {
                "receipt_id": receipt_id, "operation": receipt.operation, "expression": receipt.expression,
                "result": receipt.result, "unit": receipt.unit,
                "inputs": [{"label": i.label, "value": i.value} for i in receipt.inputs],
            }
            return data, refs, receipt
        if tool_name == "get_evidence_graph":
            entity_id = str(args.get("entity_id") or "").strip()
            name_query = str(args.get("name_query") or "").strip()
            if not entity_id and not name_query:
                raise AssistantToolError("get_evidence_graph requires 'entity_id' or 'name_query'.")
            page = _int_arg(args, "page", 1, minimum=1, maximum=50)
            handler = getattr(self.backend, "get_evidence_graph", None)
            if not callable(handler):
                raise AssistantToolError("Evidence graph traversal is not supported by this backend.")
            data = dict(
                handler(
                    self.matter_id, entity_id=entity_id, name_query=name_query,
                    page=page, document_ids=self.allowed_document_ids,
                )
            )
            refs = [
                SourceRef(
                    str(r["document_id"]), str(r.get("source_name") or ""),
                    str(r.get("location") or "Evidence graph"),
                    str(r.get("source_version_id") or ""), str(r.get("excerpt_digest") or ""),
                )
                for r in (data.get("source_refs") or ())
                if isinstance(r, Mapping) and r.get("document_id")
                and (self.allowed_document_ids is None or str(r["document_id"]) in self.allowed_document_ids)
            ]
            return data, refs, None
        if tool_name == "list_witness_inconsistencies":
            limit = _int_arg(args, "limit", 50, minimum=1, maximum=MAX_LIST_LIMIT)
            handler = getattr(self.backend, "list_witness_inconsistencies", None)
            if not callable(handler):
                raise AssistantToolError("Witness inconsistency lookup is not supported by this backend.")
            offset = _int_arg(args, "offset", 0, minimum=0)
            data = dict(handler(self.matter_id, limit=limit, offset=offset, document_ids=self.allowed_document_ids))
            refs = [
                SourceRef(
                    str(r["document_id"]), str(r.get("source_name") or ""),
                    str(r.get("location") or "Witness inconsistency"),
                    str(r.get("source_version_id") or ""), str(r.get("excerpt_digest") or ""),
                )
                for r in (data.get("source_refs") or ())
                if isinstance(r, Mapping) and r.get("document_id")
                and (self.allowed_document_ids is None or str(r["document_id"]) in self.allowed_document_ids)
            ]
            for item in data.get("inconsistencies") or ():
                clocks = account_clocks(item)
                receipt = clocks.receipt if clocks else None
                if receipt and all(ref in refs for inp in receipt.inputs for ref in inp.source_refs):
                    self._receipts[receipt.receipt_id] = receipt
            return data, refs, None
        if tool_name == "audit_missing_references":
            limit = _int_arg(args, "limit", 50, minimum=1, maximum=MAX_LIST_LIMIT)
            handler = getattr(self.backend, "audit_missing_references", None)
            if not callable(handler):
                raise AssistantToolError("Missing reference auditing is not supported by this backend.")
            offset = _int_arg(args, "offset", 0, minimum=0)
            data = dict(handler(self.matter_id, limit=limit, offset=offset, document_ids=self.allowed_document_ids))
            refs = [
                SourceRef(
                    str(r["document_id"]), str(r.get("source_name") or ""),
                    str(r.get("location") or "Reference audit"),
                    str(r.get("source_version_id") or ""), str(r.get("excerpt_digest") or ""),
                )
                for r in (data.get("source_refs") or ())
                if isinstance(r, Mapping) and r.get("document_id")
            ]
            # Triage uses the live support tokens for navigation. Model-visible
            # references have the same narrow shape as every other citation.
            data["source_refs"] = [asdict(ref) for ref in refs]
            data["missing_references"] = [
                {**entry, "referenced_in": [
                    {key: value for key, value in link.items() if key in SourceRef.__annotations__}
                    for link in entry.get("referenced_in", ())
                ]}
                for entry in data.get("missing_references", ())
            ]
            missing_count = int(data.get("missing_reference_count") or 0)
            unavail_count = int(data.get("unavailable_count") or 0)
            receipt_id = f"calc-{len(self._receipts) + 1}"
            ref_tuple = tuple(refs[:10])
            receipt = CalculationReceipt(
                receipt_id, "reference_audit",
                f"reference_audit(missing_bates_refs={missing_count}, unavailable_sources={unavail_count})",
                str(missing_count + unavail_count), "gaps",
                (
                    CalculationInput("missing_bates_refs", str(missing_count), ref_tuple),
                    CalculationInput("unavailable_sources", str(unavail_count), ref_tuple),
                ),
            )
            self._receipts[receipt_id] = receipt
            data["calculation"] = {
                "receipt_id": receipt_id, "operation": receipt.operation, "expression": receipt.expression,
                "result": receipt.result, "unit": receipt.unit,
                "inputs": [{"label": i.label, "value": i.value} for i in receipt.inputs],
            }
            return data, refs, receipt
        if tool_name == "cross_reference_entity":
            entity_id, name_query = str(args.get("entity_id") or "").strip(), str(args.get("name_query") or "").strip()
            if not entity_id and not name_query:
                raise AssistantToolError("cross_reference_entity requires 'entity_id' or 'name_query'.")
            limit = _int_arg(args, "limit", 25, minimum=1, maximum=MAX_SEARCH_LIMIT)
            offset = _int_arg(args, "offset", 0, minimum=0)
            handler = getattr(self.backend, "cross_reference_entity", None)
            if not callable(handler):
                raise AssistantToolError("Entity cross-referencing is not supported by this backend.")
            data = dict(handler(self.matter_id, entity_id=entity_id, name_query=name_query, limit=limit, offset=offset, document_ids=self.allowed_document_ids))
            refs = [
                SourceRef(str(r["document_id"]), str(r.get("source_name") or ""), str(r.get("location") or "Entity cross-reference"),
                          str(r.get("source_version_id") or ""), str(r.get("excerpt_digest") or ""))
                for r in (data.get("source_refs") or ())
                if isinstance(r, Mapping) and r.get("document_id")
                and (self.allowed_document_ids is None or str(r["document_id"]) in self.allowed_document_ids)
            ]
            return data, refs, None
        if tool_name == "read_full_text_findings":
            run_id = str(args.get("run_id") or "").strip()
            decision_filter = str(args.get("decision_filter") or "").strip()
            limit = _int_arg(args, "limit", 50, minimum=1, maximum=MAX_LIST_LIMIT)
            offset = _int_arg(args, "offset", 0, minimum=0)
            handler = getattr(self.backend, "read_full_text_findings", None)
            if not callable(handler):
                raise AssistantToolError("Full-text review findings are not supported by this backend.")
            data = dict(handler(self.matter_id, run_id=run_id, decision_filter=decision_filter, limit=limit, offset=offset, document_ids=self.allowed_document_ids))
            if self.allowed_document_ids is not None:
                if isinstance(data.get("source_refs"), list):
                    data["source_refs"] = [
                        r for r in data["source_refs"]
                        if isinstance(r, Mapping) and str(r.get("document_id") or "") in self.allowed_document_ids
                    ]
                for key in ("decisions", "range_findings"):
                    if isinstance(data.get(key), list):
                        data[key] = [
                            row for row in data[key]
                            if isinstance(row, Mapping) and str(row.get("document_id") or "") in self.allowed_document_ids
                        ]
            return data, [], None
        if tool_name == "inspect_page_image":
            doc_id = str(args.get("document_id") or "").strip()
            if not doc_id:
                raise AssistantToolError("inspect_page_image requires 'document_id'.")
            if self.allowed_document_ids is not None and doc_id not in self.allowed_document_ids:
                raise AssistantAccessError("Requested document is outside the authorized document scope.")
            page = _int_arg(args, "page", 1, minimum=1, maximum=5_000)
            focus = str(args.get("focus") or "").strip()[:400]
            handler = getattr(self.backend, "inspect_page_image", None)
            if not callable(handler):
                raise AssistantToolError("Visual page inspection is not supported by this backend.")
            data = dict(handler(self.matter_id, document_id=doc_id, page=page, focus=focus, document_ids=self.allowed_document_ids))
            refs = [
                SourceRef(str(r["document_id"]), str(r.get("source_name") or ""), str(r.get("location") or f"Page {page}"),
                          str(r.get("source_version_id") or ""), str(r.get("excerpt_digest") or ""))
                for r in (data.get("source_refs") or ()) if isinstance(r, Mapping) and r.get("document_id")
            ]
            if any(ref.document_id != doc_id for ref in refs):
                raise AssistantAccessError("Image inspection returned a different document.")
            image_digest = str(data.get("image_sha256") or "")
            if data.get("available") and re.fullmatch(r"[0-9a-f]{64}", image_digest):
                self._visual_digests.update((ref, image_digest) for ref in refs)
            return data, refs, None
        receipt_id = f"calc-{len(self._receipts) + 1}"
        precision = _int_arg(args, "precision", 6, minimum=0, maximum=12)
        receipt = run_calculation(str(args.get("operation", "")), inputs=args.get("inputs", ()),
                                  unit=str(args.get("unit", "")), precision=precision, receipt_id=receipt_id)
        if self.allowed_document_ids is not None:
            for item in receipt.inputs:
                for ref in item.source_refs:
                    if ref.document_id not in self.allowed_document_ids:
                        raise AssistantAccessError("Calculation references a source outside the authorized document scope.")
        resolved_inputs: list[CalculationInput] = []
        for item in receipt.inputs:
            if item.receipt_id:
                previous = self._receipts.get(item.receipt_id)
                if previous is None or previous.result != item.value:
                    raise AssistantToolError("Derived input does not match its prior receipt.")
                resolved_inputs.append(item)
                continue
            canonical_refs, ref_err = resolve_calc_source_refs(self.inspected_refs, item.source_refs)
            if ref_err:
                raise AssistantToolError(ref_err)
            resolved_inputs.append(replace(item, source_refs=canonical_refs))
        receipt = replace(receipt, inputs=tuple(resolved_inputs))
        calc_refs = [ref for item in receipt.inputs for ref in item.source_refs]
        self._receipts[receipt_id] = receipt
        return asdict(receipt), calc_refs, receipt

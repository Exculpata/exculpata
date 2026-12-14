"""Reconcile dated entries from authorized discovery and replay from the same cited spans."""

from __future__ import annotations

from collections import defaultdict
import csv
from dataclasses import asdict, dataclass
from datetime import date
from itertools import groupby
import re
from typing import Mapping, Sequence

from .case_assistant_calculations import (
    AssistantAccessError,
    AssistantToolError,
    CalculationInput,
    CalculationReceipt,
    SourceRef,
    run_calculation,
)
from .case_assistant_verification import is_directive
from .flow_ledger import graph_with_receipts
from .case_assistant_table_ops import (
    format_exact_decimal_value,
    ledger_rows,
    parse_decimal_value,
    parse_extracted_cells,
    parse_table_sections,
)


@dataclass(frozen=True)
class _Entry:
    day: date
    field: str
    quantity: CalculationInput | None
    transaction: str = ""


def _input(raw: str, name: str, ref: SourceRef) -> CalculationInput | None:
    if not re.fullmatch(r"(?:[+-]?[$€£]?\d[\d,]*(?:\.\d+)?|\([$€£]?\d[\d,]*(?:\.\d+)?\))", raw):
        return None
    try:
        value = parse_decimal_value(raw, name)
        if name in ("split", "outstanding") and value <= 0:
            return None
        if name in ("debit", "credit") and value < 0:
            return None
        return CalculationInput(name, format_exact_decimal_value(value), (ref,))
    except ValueError:
        return None


def _collect(
    spans: Sequence[Mapping[str, str]],
    account: str,
    gaps: list[str],
    invalid_wires: set[str],
) -> dict[tuple[str, str, str], list[_Entry]]:
    groups = defaultdict(list)
    for _, group in groupby(spans, key=lambda span: span["document_id"]):
        pages = list(group)
        found = False
        for raw, i in ledger_rows([page["text"] for page in pages]):
            page = pages[i]
            if "issuer" in raw or "share_class" in raw:
                # Owner names alone do not identify a position or a denominator.
                found = True
                if not {"issuer", "share_class", "account"}.issubset(raw):
                    gaps.append("Incomplete issuer columns. Verify owner, issuer and share class.")
                continue
            if raw.get("transaction_id") in invalid_wires:
                found = True
                continue
            if any(is_directive(val) for val in raw.values()):
                gaps.append("Instruction-like ledger row was excluded. Verify the original.")
                continue
            ref = SourceRef(
                page["document_id"],
                page["source_name"],
                page["location"],
                page["source_version_id"],
                page["excerpt_digest"],
            )
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw.get("date", "")):
                gaps.append("Ledger row has no unambiguous ISO date. Excluded from totals.")
                continue
            try:
                day = date.fromisoformat(raw["date"])
            except ValueError:
                gaps.append("Ledger row has an invalid calendar date. Excluded from totals.")
                continue
            entries = []
            if raw.get("from_account") or raw.get("to_account"):
                if not raw.get("from_account") or not raw.get("to_account") or not raw.get("amount"):
                    gaps.append(f"Incomplete transfer on {day}. Excluded from totals.")
                    continue
                entries = [
                    (raw["from_account"], "debit", raw["amount"]),
                    (raw["to_account"], "credit", raw["amount"]),
                ]
            elif raw.get("account"):
                for field in (
                    "position",
                    "shares",
                    "outstanding",
                    "split",
                    "amount",
                    "debit",
                    "credit",
                    "balance",
                ):
                    if raw.get(field):
                        entries.append((raw["account"], field, raw[field]))
            if not entries:
                gaps.append(f"Incomplete ledger row on {day}. Review missing account or movement fields.")
            for owner, field, value in entries:
                found = True
                if account and account != owner:
                    continue
                cash = field in ("amount", "debit", "credit", "balance")
                asset = raw.get("currency" if cash else "symbol", "")
                if cash:
                    currency = next((symbol for symbol in "$€£" if symbol in value), "")
                    asset = asset or currency
                quantity = _input(value, field, ref)
                if quantity is None:
                    gaps.append(f"Redacted or invalid {field} on {day}. Review the original.")
                groups[(owner, "cash" if cash else "shares", asset)].append(
                    _Entry(day, field, quantity, raw.get("transaction_id", ""))
                )
        if not found:
            gaps.append("No supported dated ledger rows in a selected source. Inspect it separately.")
    return groups


def _ordered_entries(entries: list[_Entry], gaps: list[str]) -> list[_Entry]:
    """Coalesce matching confirmations by explicit transaction ID only."""
    confirmations = defaultdict(list)
    rows = []
    for entry in entries:
        if entry.transaction:
            confirmations[(entry.transaction, entry.field)].append(entry)
        else:
            rows.append(entry)
    for items in confirmations.values():
        entry = items[0]
        if len({(e.day, e.quantity.value if e.quantity else None) for e in items}) > 1:
            gaps.append(f"Conflicting transaction confirmation on {entry.day}. Excluded from totals.")
            continue
        if entry.quantity:
            refs = tuple(dict.fromkeys(r for item in items for r in item.quantity.source_refs))
            entry = _Entry(entry.day, entry.field, CalculationInput(entry.field, entry.quantity.value, refs))
        rows.append(entry)
    return sorted(rows, key=lambda e: e.day)


def _month_gaps(first: date, last: date) -> list[str]:
    start = first.year * 12 + first.month
    end = last.year * 12 + last.month

    def label(month: int) -> str:
        year, index = divmod(month - 1, 12)
        return f"{year:04}-{index + 1:02}"

    if end <= start + 1:
        return []
    period = label(start + 1)
    if end > start + 2:
        period += " through " + label(end - 1)
    return [f"No selected ledger entry for {period}. Balances reflect recorded entries only."]


def ledger_from_spans(
    spans: Sequence[Mapping[str, str]],
    *,
    account: str = "",
    first_receipt: int = 1,
) -> tuple[list[dict], list[str], list[CalculationReceipt]]:
    """Replay the same dated rows, graph dependencies and caveats used in live review."""
    series, gaps, receipts, _ = _ledger_results(spans, account, first_receipt)
    return series, gaps, receipts


def _ledger_results(spans, account, first_receipt):
    graph, graph_nodes, invalid = graph_with_receipts(spans, namespace=f"q{first_receipt}-")
    receipts: list[CalculationReceipt] = []
    gaps = list(graph["gaps"])
    series: list[dict] = []

    def calculate(operation: str, *args: CalculationInput) -> CalculationInput:
        receipt = run_calculation(
            operation,
            inputs=[asdict(arg) for arg in args],
            receipt_id=f"calc-{first_receipt + len(receipts)}",
            precision=12 if operation == "percent" else -1,
        )
        receipts.append(receipt)
        return CalculationInput("derived", receipt.result, receipt_id=receipt.receipt_id)

    try:
        groups = _collect(spans, account, gaps, invalid)
    except (ValueError, csv.Error) as exc:
        raise AssistantToolError("Ledger table boundaries are ambiguous. Verify the original.") from exc
    for owner, category, asset in sorted(groups):
        entries = groups[owner, category, asset]
        if not asset:
            explicit = [s for key, kind, s in groups if owner == key and category == kind and s]
            if len(explicit) == 1:
                groups[owner, category, explicit[0]].extend(entries)
                gaps.append("Some entries have no unit label. Reconciliation assumes the single stated unit.")
                continue
            if explicit:
                gaps.append("Multiple units appear. Unlabeled entries are shown separately.")
        balance = outstanding = previous = None
        unresolved = False
        rows = _ordered_entries(entries, gaps)
        for day, block in groupby(rows, key=lambda e: e.day):
            if previous:
                gaps.extend(_month_gaps(previous, day))
            previous = day
            fields = defaultdict(list)
            for entry in block:
                fields[entry.field].append(entry.quantity)

            def snapshot(field: str, day=day, fields=fields):
                values = fields[field]
                if any(value is None for value in values):
                    return None
                if len({v.value for v in values}) != 1:
                    gaps.append(f"Conflicting {field} on {day}. No value selected.")
                    return None
                refs = tuple(dict.fromkeys(r for item in values for r in item.source_refs))
                return CalculationInput(field, values[0].value, refs)

            if fields["split"]:
                factor = snapshot("split")
                if not factor or not balance:
                    gaps.append(f"Cannot apply split on {day} to a verified prior balance.")
                    balance = None
                    unresolved = True
                else:
                    balance = calculate("multiply", balance, factor)
                outstanding = calculate("multiply", outstanding, factor) if outstanding and factor else None
            if fields["outstanding"]:
                outstanding = snapshot("outstanding")
            opening = "balance" if category == "cash" else "position"
            movement = ("shares", "amount", "credit", "debit")
            if fields[opening]:
                value = snapshot(opening)
                if any(fields[field] for field in movement):
                    gaps.append(f"Snapshot and movement on the same day ({day}). Verify transaction ordering.")
                    value = None
                unresolved = value is None
                balance = calculate("sum", value) if value else None
            if any(None in fields[field] for field in movement):
                unresolved = True
                balance = None
            if not unresolved:
                for field in movement:
                    for value in fields[field]:
                        if field == "debit":
                            balance = (
                                calculate("subtract", balance, value) if balance else calculate("negate", value)
                            )
                        else:
                            balance = calculate("sum", balance, value) if balance else calculate("sum", value)
            percent = None
            if category == "shares":
                if outstanding and balance:
                    percent = calculate("percent", balance, outstanding)
                else:
                    gaps.append(f"Ownership on {day} cannot be established from the selected rows.")
            series.append(
                {
                    "date": day.isoformat(),
                    "account": owner,
                    "category": category,
                    "unit": asset,
                    "needs_snapshot": unresolved,
                    "balance": balance.value if balance else None,
                    "balance_id": balance.receipt_id if balance else "",
                    "outstanding": outstanding.value if outstanding else None,
                    "percent": percent.value if percent else None,
                    "percent_id": percent.receipt_id if percent else "",
                }
            )
    if not series and not graph["holdings"] and not graph["transfers"]:
        gaps.append("No dated entries matched. A balance cannot be established.")
    if account and (graph["holdings"] or graph["transfers"]):
        gaps.append("The account filters the balance series. The linked graph covers all selected tables.")
    receipts.extend(graph_nodes)
    return series, list(dict.fromkeys(gaps)), receipts, graph


def _verify_table(backend, matter_id, source):
    """Require the displayed spreadsheet framing to agree with actual native cells.

    A note containing a pipe and a forward column number can imitate an extracted
    cell even when every coordinate is strictly increasing.
    """
    first = source.pages[0].text.strip().splitlines()
    if not first or not parse_extracted_cells(first[0]):
        return
    parser = getattr(backend, "read_structured_table", None)
    table = parser(matter_id, source.document_id) if callable(parser) else None
    if table is None:
        raise AssistantToolError("Original spreadsheet cells could not be independently checked.")
    _, columns, tagged, _, _ = table
    sections = [(page.location, page.source_version_id, page.text) for page in source.pages]
    try:
        observed = parse_table_sections(sections)
    except ValueError as exc:
        raise AssistantToolError("Ledger rows could not be verified against the original cells.") from exc
    if observed != (columns, tagged):
        raise AssistantToolError("The extracted ledger differs from the original cells.")


def _read_authorized_pages(backend, matter_id, actor_id, ids, allowed_document_ids):
    if (
        not isinstance(ids, (list, tuple))
        or not ids
        or any(not isinstance(key, str) or not key.strip() for key in ids)
    ):
        raise AssistantToolError("Provide non-empty document_ids for ledger reconciliation.")
    if allowed_document_ids is not None and not set(ids).issubset(allowed_document_ids):
        raise AssistantAccessError("Ledger source outside the authorized scope.")
    verify = getattr(backend, "verify_original", None)
    if not callable(verify):
        raise AssistantToolError("This backend cannot verify ledger originals.")
    spans = []
    refs = []
    for doc_id in sorted(set(ids)):
        if not backend.authorize(matter_id, actor_id):
            raise AssistantAccessError("Matter access denied.")
        verify_role = getattr(backend, "verify_solver_role", None)
        if callable(verify_role):
            verify_role(matter_id, doc_id)
        source = backend.read_source(matter_id, doc_id, start_page=1, end_page=None)
        if source is None or source.document_id != doc_id:
            raise AssistantAccessError("Ledger source unavailable in this matter.")
        if not source.pages or source.truncated or len(source.pages) < source.total_pages:
            raise AssistantToolError(
                "Incomplete source. Inspect missing or unreadable pages before reconciliation."
            )
        _verify_table(backend, matter_id, source)
        for page in source.pages:
            if not page.excerpt_digest or not page.source_version_id:
                raise AssistantToolError("Ledger input lacks a verifiable source version or digest.")
            ref = SourceRef(
                doc_id, source.source_name, page.location, page.source_version_id, page.excerpt_digest
            )
            refs.append(ref)
            spans.append({**asdict(ref), "text": page.text})
    return spans, refs


def recheck_solver_sources(backend, matter_id, actor_id, document_ids):
    """Fail closed if an original or access grant changed during a calculation."""
    ids = document_ids
    verify = getattr(backend, "verify_original", None)
    if not callable(verify):
        raise AssistantToolError("This backend cannot verify solver originals.")
    try:
        for key in sorted(set(ids)):
            verify(matter_id, key)
            verify_role = getattr(backend, "verify_solver_role", None)
            if callable(verify_role):
                verify_role(matter_id, key)
    except (ValueError, OSError, KeyError) as exc:
        raise AssistantToolError("Ledger original failed integrity verification.") from exc
    if not backend.authorize(matter_id, actor_id):
        raise AssistantAccessError("Matter access denied.")


def verified_solver_spans(backend, matter_id, actor_id, document_ids, allowed_document_ids):
    """Use the same complete-page and native-cell checks as the ledger tool."""
    spans, _ = _read_authorized_pages(backend, matter_id, actor_id, document_ids, allowed_document_ids)
    recheck_solver_sources(backend, matter_id, actor_id, document_ids)
    return spans


def reconcile_ledger(
    backend,
    matter_id: str,
    actor_id: str,
    args: Mapping[str, object],
    allowed_document_ids: frozenset[str] | None,
    *,
    first_receipt: int,
) -> tuple[dict, list[SourceRef], list[CalculationReceipt], dict]:
    """Read an explicit selection through the live authority and publish only after revalidation."""
    if set(args) - {"document_ids", "account"}:
        raise AssistantToolError("Ledger inputs are document_ids and an optional account.")
    ids = args.get("document_ids")
    account = args.get("account", "")
    if not isinstance(account, str) or len(account) > 120:
        raise AssistantToolError("Invalid ledger account.")
    spans, refs = _read_authorized_pages(backend, matter_id, actor_id, ids, allowed_document_ids)
    series, gaps, receipts, graph = _ledger_results(spans, account, first_receipt)
    recheck_solver_sources(backend, matter_id, actor_id, ids)
    query = {
        "account": account,
        "first_receipt": first_receipt,
        "source_refs": [asdict(ref) for ref in refs],
        "gaps": gaps,
    }
    payload = {
        **query,
        "spans": spans,
        "series": series,
        "graph": graph,
        "partial": bool(gaps),
        "calculations": [asdict(receipt) for receipt in receipts],
    }
    return payload, refs, receipts, query

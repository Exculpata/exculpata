"""Typed premises and deterministic arithmetic shared by the assistant and its ledgers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, Inexact, InvalidOperation, localcontext
from typing import Mapping, Sequence

from .case_assistant_table_ops import (
    compute_time_delta as _compute_time_delta,
    format_decimal_value as _ops_format_decimal,
    format_exact_decimal_value as _ops_format_exact_decimal,
    parse_decimal_value as _ops_parse_decimal,
)
from .case_assistant_verification import norm_num

MAX_CALC_INPUTS = 5_000
ALLOWED_CALC_OPS = frozenset(
    {
        "sum",
        "subtract",
        "negate",
        "multiply",
        "divide",
        "percent",
        "days_between",
        "minutes_between",
        "seconds_between",
        "running_balance",
    }
)
_CALC_PRECISION = 64
_MAX_CALC_EXPONENT = 24


class AssistantToolError(ValueError):
    """Structured, fail-closed error for invalid tool names or arguments."""


class AssistantAccessError(PermissionError):
    """Matter authorization or document-scope violation."""


@dataclass(frozen=True)
class SourceRef:
    document_id: str
    source_name: str
    location: str
    source_version_id: str = ""
    excerpt_digest: str = ""


@dataclass(frozen=True)
class CalculationInput:
    label: str
    value: str
    source_refs: tuple[SourceRef, ...] = ()
    receipt_id: str = ""


@dataclass(frozen=True)
class CalculationReceipt:
    receipt_id: str
    operation: str
    expression: str
    result: str
    unit: str
    inputs: tuple[CalculationInput, ...]
    precision: int = 6


def _parse_decimal(raw: object, label: str) -> Decimal:
    try:
        return _ops_parse_decimal(raw, label, precision=_CALC_PRECISION, max_exponent=_MAX_CALC_EXPONENT)
    except ValueError as exc:
        raise AssistantToolError(str(exc)) from exc


def _format_decimal(value: Decimal, precision: int) -> str:
    try:
        return _ops_format_decimal(value, precision)
    except ValueError as exc:
        raise AssistantToolError(str(exc)) from exc


def _parse_ref(raw: Mapping[str, object]) -> SourceRef:
    if set(raw).difference(SourceRef.__annotations__):
        raise AssistantToolError("Copy only the source reference fields returned by the tool.")
    doc_id, source_name, location = (
        str(raw.get(k, "")).strip() for k in ("document_id", "source_name", "location")
    )
    if not (doc_id and source_name and location):
        raise AssistantToolError("Source reference requires document_id, source_name, and location.")
    return SourceRef(
        doc_id,
        source_name,
        location,
        str(raw.get("source_version_id", "")).strip(),
        str(raw.get("excerpt_digest", "")).strip(),
    )


def _parse_calc_inputs(raw_inputs: object) -> tuple[CalculationInput, ...]:
    if (
        not isinstance(raw_inputs, Sequence)
        or isinstance(raw_inputs, (str, bytes))
        or not 1 <= len(raw_inputs) <= MAX_CALC_INPUTS
    ):
        raise AssistantToolError(f"Calculation requires between 1 and {MAX_CALC_INPUTS} inputs.")
    parsed: list[CalculationInput] = []
    for item in raw_inputs:
        if not isinstance(item, Mapping):
            raise AssistantToolError("Each calculation input must be an object.")
        label, value = str(item.get("label", "")).strip(), str(item.get("value", "")).strip()
        raw_refs = item.get("source_refs")
        if raw_refs is None:
            raw_refs = ()
        if not (label and value) or not isinstance(raw_refs, Sequence) or isinstance(raw_refs, (str, bytes)):
            raise AssistantToolError(
                "Each calculation input requires label, value, and optional source_refs list."
            )
        refs: list[SourceRef] = []
        for entry in raw_refs:
            if not isinstance(entry, Mapping):
                raise AssistantToolError(
                    "Each source_ref must be an object with document_id, source_name, and location."
                )
            refs.append(_parse_ref(entry))
        upstream = item.get("receipt_id", "")
        if not isinstance(upstream, str) or (upstream and refs):
            raise AssistantToolError("An input must cite either a prior receipt or its original source.")
        parsed.append(CalculationInput(label, value, tuple(refs), upstream))
    return tuple(parsed)


def run_calculation(
    operation: str,
    *,
    inputs: Sequence[Mapping[str, object]],
    unit: str = "",
    precision: int = 6,
    receipt_id: str = "calc-1",
) -> CalculationReceipt:
    if operation not in ALLOWED_CALC_OPS:
        raise AssistantToolError(f"Unsupported calculation operation: {operation!r}.")
    exact = precision == -1 and operation in {"sum", "subtract", "negate", "multiply"}
    if type(precision) is not int or not (exact or 0 <= precision <= 12):
        raise AssistantToolError("precision must be an integer between 0 and 12.")
    parsed = _parse_calc_inputs(inputs)
    if operation == "days_between":
        if len(parsed) != 2:
            raise AssistantToolError("days_between requires exactly 2 ISO date inputs.")
        try:
            delta = (date.fromisoformat(parsed[1].value) - date.fromisoformat(parsed[0].value)).days
        except ValueError as exc:
            raise AssistantToolError("days_between inputs must be ISO YYYY-MM-DD dates.") from exc
        return CalculationReceipt(
            receipt_id,
            operation,
            f"{parsed[1].value} - {parsed[0].value} = {delta} days",
            str(delta),
            unit or "days",
            parsed,
            precision,
        )
    if operation in {"minutes_between", "seconds_between"}:
        if len(parsed) != 2:
            raise AssistantToolError(f"{operation} requires exactly 2 timestamp or ISO-8601 datetime inputs.")
        try:
            expr, formatted, default_unit = _compute_time_delta(
                operation,
                parsed[0].value,
                parsed[1].value,
                precision=precision,
            )
        except ValueError as exc:
            raise AssistantToolError(str(exc)) from exc
        return CalculationReceipt(
            receipt_id, operation, expr, formatted, unit or default_unit, parsed, precision
        )
    numbers = [_parse_decimal(item.value, item.label) for item in parsed]
    try:
        with localcontext() as ctx:
            ctx.prec = _CALC_PRECISION
            if operation not in {"divide", "percent"}:
                ctx.traps[Inexact] = True
            if operation == "negate":
                if len(numbers) != 1:
                    raise AssistantToolError("negate requires exactly one input.")
                result = numbers[0].copy_negate()
                expr = f"-({parsed[0].value})"
            elif operation == "sum":
                result = Decimal(0)
                for value in numbers:
                    result += value
                expr = " + ".join(f"{i.label}({i.value})" for i in parsed)
            elif operation == "subtract":
                if len(numbers) < 2:
                    raise AssistantToolError("subtract requires at least 2 inputs.")
                subtrahend = Decimal(0)
                for value in numbers[1:]:
                    subtrahend += value
                result = numbers[0] - subtrahend
                expr = f"{parsed[0].label}({parsed[0].value}) - " + " - ".join(
                    f"{i.label}({i.value})" for i in parsed[1:]
                )
            elif operation == "multiply":
                if not 2 <= len(numbers) <= 50:
                    raise AssistantToolError("multiply requires between 2 and 50 inputs.")
                result = Decimal(1)
                for value in numbers:
                    result *= value
                expr = " * ".join(f"{i.label}({i.value})" for i in parsed)
            elif operation in {"divide", "percent"}:
                if len(numbers) != 2 or numbers[1] == 0:
                    raise AssistantToolError(f"{operation} requires 2 inputs with a non-zero denominator.")
                result = (numbers[0] / numbers[1]) * (Decimal(100) if operation == "percent" else Decimal(1))
                expr = f"({parsed[0].label}({parsed[0].value}) / {parsed[1].label}({parsed[1].value}))" + (
                    " * 100" if operation == "percent" else ""
                )
                unit = unit or ("%" if operation == "percent" else "")
            else:
                running, steps = Decimal(0), []
                for item, value in zip(parsed, numbers, strict=True):
                    running += value
                    steps.append(f"{item.label}({item.value})->{_format_decimal(running, precision)}")
                result, expr = running, "; ".join(steps)
    except (InvalidOperation, ArithmeticError) as exc:
        raise AssistantToolError("Calculation exceeded supported numeric bounds.") from exc
    formatted = _format_exact_decimal(result) if exact else _format_decimal(result, precision)
    return CalculationReceipt(
        receipt_id, operation, f"{expr} = {formatted}", formatted, unit, parsed, precision
    )


def _format_exact_decimal(value: Decimal) -> str:
    try:
        return _ops_format_exact_decimal(value, precision=_CALC_PRECISION)
    except ValueError as exc:
        raise AssistantToolError(str(exc)) from exc


def collect_calc_premise_refs(
    calc_ids: Sequence[str],
    receipts: Mapping[str, CalculationReceipt],
) -> list[SourceRef]:
    """Follow only upstream inputs, retaining the unique unreferenced link from legacy receipts."""

    def legacy_parent(key: str, value: str) -> str | None:
        match = None
        for prior_id, prior in receipts.items():
            if prior_id == key:
                break
            if norm_num(prior.result) == norm_num(value):
                if match is not None:
                    return None
                match = prior_id
        return match

    refs: dict[SourceRef, None] = {}
    remaining = list(calc_ids)
    seen: set[str] = set()
    while remaining:
        key = remaining.pop()
        if key in seen or key not in receipts:
            continue
        seen.add(key)
        for item in receipts[key].inputs:
            if item.source_refs:
                refs.update(dict.fromkeys(item.source_refs))
            elif upstream := item.receipt_id or legacy_parent(key, item.value):
                remaining.append(upstream)
    return list(refs)

"""Join compiled originals and existing passage solvers after discovery-role admission."""
from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256
from pathlib import PurePosixPath

from .artifact_inspection import get_artifact_report
from .case_assistant_calculations import AssistantToolError, SourceRef
from .case_assistant_ledger import recheck_solver_sources, verified_solver_spans
from .case_assistant_verification import is_directive
from .evidence_timeline import compile_timeline
from .flow_ledger import ownership_bounds, reconcile_flows, trace_funds
from .movement_solver import solve_movement
from .upload_contracts import MOBILE_MEDIA_TYPES


def _navigation(backend, matter_id, doc, gaps):
    """Bind navigation to actual extracted pages. Only original cells supply compiled quantities."""
    source = backend.read_source(matter_id, doc.document_id, start_page=1, end_page=None)
    if not source or source.document_id != doc.document_id:
        raise AssistantToolError("Original unavailable during inspection.")
    if source.truncated or len(source.pages) < source.total_pages:
        gaps.append(f"{doc.document_id}: incomplete text coverage. Check the original page locators.")
    for page in source.pages:
        if (page.source_version_id != doc.version_id or not page.location
                or page.excerpt_digest != sha256(page.text.encode()).hexdigest()):
            raise AssistantToolError("Page identity changed during the calculation.")
        yield asdict(SourceRef(doc.document_id, doc.display_name, page.location, doc.version_id, page.excerpt_digest))


def _traces(statement):
    pages = statement["pages"]
    first = pages[0]
    if not statement["balanced"] or first["opening_traced"] is None:
        return []
    if any(page["opening_traced"] is True for page in pages[1:]):
        raise ValueError("Conflicting opening balance tracing markers across pages.")
    events = [dict(**first["opening_at"], currency=statement["currency"], amount=first["opening"],
                   traced=first["opening_traced"]), *statement["entries"]]
    return [trace_funds(events, model=model) for model in ("LIBR", "FIFO", "LIFO")]


def append_financial_results(result, reports):
    statements, traces, bounds = [], [], []
    for report in reports:
        identity = {key: report[key] for key in ("document_id", "source_version_id")}
        key = identity["document_id"]
        if "statement" in report:
            book = dict(**report["statement"], **identity)
            statements.append(book)
            try:
                if any(is_directive(row["description"]) for row in book["entries"]):
                    raise ValueError("Instruction-like text requires review before tracing.")
                traces.extend(dict(**trace, **identity) for trace in _traces(book))
            except ValueError as exc:
                result["gaps"].append(f"{key}: {exc}")
        chain = report.get("interests")
        if chain and not chain["gaps"]:
            try:
                if any(is_directive(value) for row in chain["holdings"] for value in row.values()
                       if isinstance(value, str)):
                    raise ValueError("Instruction-like text cannot establish an ownership chain.")
                bounds.append(dict(**ownership_bounds(chain["holdings"]), **identity))
            except ValueError as exc:
                result["gaps"].append(f"{key}: {exc}")
    result.update(statements=statements, traces=traces, ownership_bounds=bounds)


def analyze_records(backend, matter_id, name, docs, scope, *, wait):
    """Keep original-byte compilations separate from the passage-table grammar."""
    ids = sorted(docs)
    recheck_solver_sources(backend, matter_id, backend.actor_id, ids)
    financial = name == "reconcile_flows"
    reports, legacy, refs, gaps = [], [], [], []
    timeline, placed = (None, set()) if financial else compile_timeline(backend, matter_id, docs, refs, wait=wait)
    for key in ids:
        if key in placed:
            continue
        doc = docs[key]
        suffix = PurePosixPath(doc.display_name).suffix.casefold()
        if suffix in {".csv", ".tsv", ".xlsx", ".pdf", *MOBILE_MEDIA_TYPES}:
            report = get_artifact_report(backend, matter_id, doc, wait=wait)
            if report["status"] in {"pending", "withheld"}:
                gaps.extend(f"{key}: {gap}" for gap in report["gaps"])
                if suffix == ".pdf" or suffix in MOBILE_MEDIA_TYPES:
                    continue
            if any(field in report for field in ("statement", "interests", "carrier", "mobile")):
                reports.append(report)
                gaps.extend(f"{key}: {gap}" for gap in report["gaps"])
                refs.extend(_navigation(backend, matter_id, doc, gaps))
                continue
            if suffix == ".pdf" or suffix in MOBILE_MEDIA_TYPES:
                gaps.append(f"{key}: no verified structured rows in this original.")
                continue
        legacy.append(key)
    spans = verified_solver_spans(backend, matter_id, backend.actor_id, legacy, scope) if legacy else []
    if financial:
        result = reconcile_flows(spans, compiled=any("statement" in r or "interests" in r for r in reports))
        append_financial_results(result, reports)
    else:
        result = solve_movement(spans, observations=reports)
        if timeline is not None:
            result["timeline"] = timeline
            gaps.extend(timeline["gaps"])
    result["gaps"].extend(gaps)
    refs.extend({key: span[key] for key in SourceRef.__annotations__} for span in spans)
    result.update(source_refs=refs, spans=spans)
    recheck_solver_sources(backend, matter_id, backend.actor_id, ids)
    return result

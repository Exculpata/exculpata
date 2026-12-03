"""Serialized payload measurement, content-free section logging, and bounded answer compaction.

Preserves the 100,000-character limit in WorkspaceStore.finish_answer_job by
deduplicating repeated excerpts/citations, bounding large traces and receipt
input lists, and falling back to saved search leads and source links when
synthesis or optional details exceed the save budget.
"""
from __future__ import annotations

from collections import Counter
import copy
import json
import logging
from typing import Mapping, Sequence

MAX_SAVED_ANSWER_PAYLOAD_CHARS = 100_000
MAX_SAVED_ANSWER_CONTENT_CHARS = 20_000
TARGET_SAVED_ANSWER_PAYLOAD_CHARS = 96_000
MAX_LEAD_EXCERPT_CHARS = 220
MAX_STORED_RECEIPT_INPUTS = 16
MAX_STORED_TRACE_STEPS = 40
MAX_STORED_TRACE_ERROR_CHARS = 120
MAX_STORED_PROPOSAL_DETAIL_CHARS = 600
OVERFLOW_FALLBACK_NOTICE = (
    "The synthesized summary exceeded the save limit and was omitted. "
    "Saved search leads and source links are preserved below for direct review."
)

_LOGGER = logging.getLogger("case_intelligence.payload_budget")


def serialized_char_count(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def measure_payload_sections(payload: Mapping[str, object]) -> dict[str, int]:
    """Return exact serialized character counts by payload section (counts only)."""
    counts: dict[str, int] = {}
    ca = payload.get("case_assistant")
    known_top = {
        "claims",
        "search_leads",
        "source_matches",
        "source_coverage",
        "search_coverage",
        "search_subqueries",
        "review_scope",
        "limitation",
        "source_limitation",
        "case_assistant",
    }
    for key in (
        "claims",
        "search_leads",
        "source_matches",
        "source_coverage",
        "search_coverage",
        "search_subqueries",
        "review_scope",
    ):
        if key in payload and payload[key] is not None:
            counts[key] = serialized_char_count(payload[key])
    if isinstance(ca, Mapping):
        for subkey in (
            "receipts",
            "proposals",
            "trace",
            "gaps",
            "competing_accounts",
            "verification_diagnostics",
        ):
            if subkey in ca and ca[subkey] is not None:
                counts[f"case_assistant.{subkey}"] = serialized_char_count(ca[subkey])
    other = {k: v for k, v in payload.items() if k not in known_top}
    if other:
        counts["other"] = serialized_char_count(other)
    counts["total"] = serialized_char_count(dict(payload))
    return counts


def log_payload_section_counts(
    counts: Mapping[str, int],
    *,
    compacted: bool = False,
    trimmed_sections: Sequence[str] = (),
    outcome: str = "saved",
) -> None:
    """Log serialized character counts by section only (never evidence, prompts, keys, or filenames)."""
    parts = [
        f"{section}={int(size)}"
        for section, size in sorted(counts.items())
        if section != "total" and int(size) > 0
    ]
    trimmed = ",".join(trimmed_sections) if trimmed_sections else "none"
    _LOGGER.info(
        "Answer payload size (%s): total=%d compacted=%s trimmed=%s sections=[%s]",
        outcome,
        int(counts.get("total", 0)),
        "true" if compacted else "false",
        trimmed,
        " ".join(parts) if parts else "empty",
    )


def deduplicate_leads(
    leads: Sequence[Mapping[str, object]],
    *,
    max_leads: int = 25,
    max_excerpt_chars: int = MAX_LEAD_EXCERPT_CHARS,
) -> list[dict[str, object]]:
    """Deduplicate retrieved leads and store bounded short excerpts + source links."""
    out: list[dict[str, object]] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in leads:
        if not isinstance(raw, Mapping):
            continue
        doc_id = str(raw.get("document_id") or "").strip()
        loc = str(raw.get("location") or "").strip()
        token = str(raw.get("unit_support_token") or raw.get("support_token") or "").strip()
        key = (token or doc_id, loc, str(raw.get("attachment_name") or "").strip())
        if key in seen:
            continue
        seen.add(key)
        excerpt = " ".join(str(raw.get("excerpt") or "").split()).strip()
        if len(excerpt) > max_excerpt_chars:
            excerpt = excerpt[: max_excerpt_chars - 1].rstrip() + "…"
        entry: dict[str, object] = {
            "rank": int(raw.get("rank") or (len(out) + 1)),
            "document_id": doc_id,
            "source_version_id": str(raw.get("source_version_id") or ""),
            "source_name": str(raw.get("source_name") or ""),
            "location": loc,
            "excerpt": excerpt,
            "href": str(raw.get("href") or raw.get("open_href") or raw.get("support_href") or ""),
            "open_href": str(raw.get("open_href") or raw.get("href") or ""),
            "support_href": str(raw.get("support_href") or raw.get("href") or ""),
            "excerpt_digest": str(raw.get("excerpt_digest") or ""),
            "chunk_id": str(raw.get("chunk_id") or ""),
            "unit_number": int(raw.get("unit_number") or 1),
            "evidence_kind": str(raw.get("evidence_kind") or "document"),
        }
        if token:
            entry["unit_support_token"] = token
        if raw.get("bates_label"):
            entry["bates_label"] = str(raw["bates_label"])
        if raw.get("attachment_name"):
            entry["attachment_name"] = str(raw["attachment_name"])
        if raw.get("matched_signals"):
            entry["matched_signals"] = [str(s) for s in raw["matched_signals"]][:5]
        out.append(entry)
        if len(out) >= max_leads:
            break
    return out


def _strip_repeated_excerpts_in_citations(citations: object) -> None:
    if not isinstance(citations, list):
        return
    seen_tokens: set[str] = set()
    deduped = []
    for item in citations:
        if not isinstance(item, dict):
            continue
        item.pop("excerpt", None)
        token = str(item.get("support_token") or "")
        key = token or f"{item.get('document_id')}|{item.get('location')}"
        if key in seen_tokens:
            continue
        seen_tokens.add(key)
        deduped.append(item)
    citations[:] = deduped


def _compact_receipts_baseline(receipts: object) -> bool:
    """Bound receipt input lists and stop duplicating source_refs already stored in citations."""
    changed = False
    if not isinstance(receipts, list):
        return False
    for rec in receipts:
        if not isinstance(rec, dict):
            continue
        _strip_repeated_excerpts_in_citations(rec.get("citations"))
        inputs = rec.get("inputs")
        if isinstance(inputs, list):
            total_inputs = len(inputs)
            if total_inputs > MAX_STORED_RECEIPT_INPUTS or any(
                isinstance(inp, Mapping) and inp.get("source_refs") for inp in inputs
            ):
                compact_inputs = [
                    {"value": str(inp.get("value") or "")[:64]}
                    for inp in inputs[:MAX_STORED_RECEIPT_INPUTS]
                    if isinstance(inp, Mapping)
                ]
                rec["input_count"] = int(rec.get("input_count") or total_inputs)
                if total_inputs > len(compact_inputs):
                    rec["inputs_omitted"] = total_inputs - len(compact_inputs)
                rec["inputs"] = compact_inputs
                changed = True
    return changed


def _compact_trace_baseline(ca: dict[str, object]) -> bool:
    trace = ca.get("trace")
    if not isinstance(trace, list):
        return False
    changed = False
    tool_counts = dict(sorted(Counter(str(step.get("tool_name") or "unknown") for step in trace if isinstance(step, Mapping)).items()))
    ca["trace_summary"] = {"total_steps": len(trace), "tool_counts": tool_counts}
    if len(trace) > MAX_STORED_TRACE_STEPS:
        trace = trace[:MAX_STORED_TRACE_STEPS]
        ca["trace_omitted"] = int(ca["trace_summary"]["total_steps"]) - len(trace)
        changed = True
    cleaned = []
    for step in trace:
        if not isinstance(step, Mapping):
            continue
        err = str(step.get("error") or "")
        if len(err) > MAX_STORED_TRACE_ERROR_CHARS:
            err = err[: MAX_STORED_TRACE_ERROR_CHARS - 1] + "…"
            changed = True
        entry: dict[str, object] = {
            "tool_name": str(step.get("tool_name") or ""),
            "status": str(step.get("status") or ""),
            "elapsed_ms": int(step.get("elapsed_ms") or 0),
            "cited_count": int(step.get("cited_count") or 0),
        }
        if err:
            entry["error"] = err
        cleaned.append(entry)
    ca["trace"] = cleaned
    return changed


def _compact_coverage(coverage: Mapping[str, object] | None, *, max_unsearched: int = 20) -> dict[str, object] | None:
    if not isinstance(coverage, Mapping):
        return None
    out = dict(coverage)
    unsearched = out.get("unsearched_items")
    if isinstance(unsearched, (list, tuple)) and len(unsearched) > max_unsearched:
        out["unsearched_items"] = list(unsearched[:max_unsearched])
        out["unsearched_omitted"] = len(unsearched) - max_unsearched
    trunc = out.get("truncated_items")
    if isinstance(trunc, (list, tuple)) and len(trunc) > 10:
        out["truncated_items"] = list(trunc[:10])
    return out


def compact_answer_payload(
    content: str,
    payload: Mapping[str, object],
    *,
    fallback_leads: Sequence[Mapping[str, object]] = (),
    fallback_coverage: Mapping[str, object] | None = None,
    fallback_subqueries: Sequence[Mapping[str, object]] = (),
    max_chars: int = MAX_SAVED_ANSWER_PAYLOAD_CHARS,
) -> tuple[str, dict[str, object], dict[str, object]]:
    """Compact an answer payload to fit strictly within ``max_chars`` while preserving search leads & links.

    Returns ``(compacted_content, compacted_payload, metadata)``.
    """
    working: dict[str, object] = copy.deepcopy(dict(payload))
    trimmed_sections: list[str] = []

    # Baseline deduplication of citations/excerpts and receipt input refs
    if isinstance(working.get("claims"), list):
        for claim in working["claims"]:
            if isinstance(claim, dict):
                _strip_repeated_excerpts_in_citations(claim.get("citations"))
    if isinstance(working.get("source_matches"), list):
        _strip_repeated_excerpts_in_citations(working["source_matches"])
    if isinstance(working.get("search_leads"), list):
        working["search_leads"] = deduplicate_leads(working["search_leads"])
    elif fallback_leads:
        working["search_leads"] = deduplicate_leads(fallback_leads)
    if fallback_coverage is not None and "search_coverage" not in working:
        working["search_coverage"] = _compact_coverage(fallback_coverage)
    elif isinstance(working.get("search_coverage"), Mapping):
        working["search_coverage"] = _compact_coverage(working["search_coverage"])
    if fallback_subqueries and "search_subqueries" not in working:
        working["search_subqueries"] = [dict(sq) for sq in fallback_subqueries[:6]]

    ca = working.get("case_assistant")
    if isinstance(ca, dict):
        if _compact_receipts_baseline(ca.get("receipts")):
            trimmed_sections.append("case_assistant.receipts.inputs")
        if _compact_trace_baseline(ca):
            trimmed_sections.append("case_assistant.trace")
        if isinstance(ca.get("proposals"), list):
            for prop in ca["proposals"]:
                if isinstance(prop, dict):
                    _strip_repeated_excerpts_in_citations(prop.get("citations"))

    def current_size() -> int:
        return serialized_char_count(working)

    target = min(max_chars - 1_500, TARGET_SAVED_ANSWER_PAYLOAD_CHARS) if max_chars >= 4_000 else max_chars
    safe_content = str(content or "")
    synthesis_overflowed = False

    # Step 1: Drop optional receipt input lists completely (keep expression, result, citations, input_count)
    if current_size() > target and isinstance(ca, dict) and isinstance(ca.get("receipts"), list):
        for rec in ca["receipts"]:
            if isinstance(rec, dict) and "inputs" in rec:
                rec.pop("inputs", None)
        if "case_assistant.receipts.inputs" not in trimmed_sections:
            trimmed_sections.append("case_assistant.receipts.inputs")

    # Step 2: Collapse trace list into summary counts only
    if current_size() > target and isinstance(ca, dict) and ca.get("trace"):
        ca["trace"] = []
        if "case_assistant.trace" not in trimmed_sections:
            trimmed_sections.append("case_assistant.trace")

    # Step 3: Trim optional proposal details, then drop optional proposals if still over cap
    if current_size() > target and isinstance(ca, dict) and isinstance(ca.get("proposals"), list) and ca["proposals"]:
        for prop in ca["proposals"]:
            if isinstance(prop, dict):
                detail = str(prop.get("detail") or "")
                if len(detail) > MAX_STORED_PROPOSAL_DETAIL_CHARS:
                    prop["detail"] = detail[: MAX_STORED_PROPOSAL_DETAIL_CHARS - 1].rstrip() + "…"
                if isinstance(prop.get("citations"), list) and len(prop["citations"]) > 3:
                    prop["citations"] = prop["citations"][:3]
        trimmed_sections.append("case_assistant.proposals")
        if current_size() > target:
            ca["proposals_omitted_for_size"] = len(ca["proposals"])
            ca["proposals"] = []

    # Step 4: Bound gaps, competing_accounts, and per-claim citation lists
    if current_size() > target and isinstance(ca, dict):
        for field_name in ("gaps", "competing_accounts"):
            items = ca.get(field_name)
            if isinstance(items, list) and items:
                ca[field_name] = [str(item)[:300] for item in items[:12]]
                trimmed_sections.append(f"case_assistant.{field_name}")
    if current_size() > target and isinstance(working.get("claims"), list):
        for claim in working["claims"]:
            if isinstance(claim, dict) and isinstance(claim.get("citations"), list) and len(claim["citations"]) > 4:
                claim["citations"] = claim["citations"][:4]
        trimmed_sections.append("claims_citations")

    # Step 5: Synthesis overflow fallback — drop oversized synthesis prose/claims, preserve saved leads & source links!
    if current_size() > max_chars or len(safe_content) > MAX_SAVED_ANSWER_CONTENT_CHARS:
        synthesis_overflowed = True
        trimmed_sections.append("synthesis_fallback")
        preserved_leads = working.get("search_leads") or deduplicate_leads(fallback_leads)
        preserved_matches = list(working.get("source_matches") or [])
        fallback_payload: dict[str, object] = {
            "kind": "not-supported",
            "answerable": False,
            "model_called": bool(working.get("model_called", True)),
            "introduction": OVERFLOW_FALLBACK_NOTICE,
            "claims": [],
            "limitation": None,
            "missing_information": OVERFLOW_FALLBACK_NOTICE,
            "search_leads": deduplicate_leads(preserved_leads, max_leads=25, max_excerpt_chars=MAX_LEAD_EXCERPT_CHARS),
            "source_matches": preserved_matches[:25],
        }
        if working.get("search_coverage"):
            fallback_payload["search_coverage"] = _compact_coverage(working["search_coverage"])
        if working.get("search_subqueries"):
            fallback_payload["search_subqueries"] = list(working["search_subqueries"])[:6]
        if working.get("source_coverage"):
            fallback_payload["source_coverage"] = working["source_coverage"]
        if isinstance(ca, dict):
            fallback_payload["case_assistant"] = {
                "receipts": [],
                "gaps": [str(g)[:240] for g in (ca.get("gaps") or ())[:8]],
                "competing_accounts": [],
                "proposals": [],
                "trace": [],
                "trace_summary": ca.get("trace_summary") or {},
                "turns_used": int(ca.get("turns_used") or 0),
                "omitted_findings": int(ca.get("omitted_findings") or 0),
                "verification_diagnostics": ca.get("verification_diagnostics") or {},
            }
        working = fallback_payload
        safe_content = OVERFLOW_FALLBACK_NOTICE

    # Step 6: Hard guarantee under max_chars even for pathological lead lists
    if current_size() > max_chars and isinstance(working.get("search_leads"), list):
        working["search_leads"] = deduplicate_leads(working["search_leads"], max_leads=12, max_excerpt_chars=140)
        if isinstance(working.get("source_matches"), list):
            working["source_matches"] = working["source_matches"][:12]
        trimmed_sections.append("search_leads.cap")

    if len(safe_content) > MAX_SAVED_ANSWER_CONTENT_CHARS:
        safe_content = safe_content[: MAX_SAVED_ANSWER_CONTENT_CHARS - 1].rstrip() + "…"
        trimmed_sections.append("content")

    counts = measure_payload_sections(working)
    compacted = bool(trimmed_sections)
    if compacted:
        working["payload_compaction"] = {
            "compacted": True,
            "synthesis_fallback": synthesis_overflowed,
            "trimmed_sections": list(dict.fromkeys(trimmed_sections)),
            "total_chars": counts["total"],
        }
        counts = measure_payload_sections(working)

    log_payload_section_counts(
        counts,
        compacted=compacted,
        trimmed_sections=tuple(dict.fromkeys(trimmed_sections)),
        outcome="fallback_leads" if synthesis_overflowed else ("compacted" if compacted else "within_budget"),
    )
    return safe_content, working, {
        "compacted": compacted,
        "synthesis_fallback": synthesis_overflowed,
        "trimmed_sections": list(dict.fromkeys(trimmed_sections)),
        "section_chars": counts,
    }

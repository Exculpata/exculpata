"""Defense investigation backend helpers for WorkbenchToolBackend (graph, inconsistencies, reference audit)."""
from __future__ import annotations

from dataclasses import asdict, is_dataclass, replace as dc_replace
import re
from typing import Mapping
import unicodedata

from .case_assistant_tools import match_bates_span
from .evidence_graph import EvidenceGraphService
from .exact_search import tokenize_text
from .full_text_review import FullTextReviewLedger
from .matter_knowledge import MatterKnowledgeService
from .review_bench_v2 import Candidate
from .witness_inconsistency import WitnessInconsistencyService


def register_account_citation(
    backend,
    matter,
    store,
    *,
    document_id: str,
    source_name: str,
    location: str,
    source_version_id: str,
    excerpt: str,
    excerpt_digest: str = "",
    support_token: str = "",
) -> dict[str, object]:
    """Resolve and register a saved account's exact original citation in the backend citation cache."""
    wc = None
    if support_token:
        try:
            doc, units, index = backend.bench._find_support(matter, support_token, store=store)
            if doc.document_id == document_id:
                wc = backend._unit_citation(matter, store, doc, index + 1, units[index])
        except KeyError:
            wc = None
    if wc is None:
        candidate = Candidate(
            matter_id=matter.matter_id,
            document_id=document_id,
            chunk_id=f"acct-{document_id[:8]}",
            source_name=source_name,
            page_number=1,
            text=excerpt,
            score=1.0,
            line_start=None,
            line_end=None,
            source_version_id=source_version_id,
            excerpt_digest=excerpt_digest,
            location_label=location or None,
        )
        wc = backend.bench._citation(matter, candidate, store=store)
        updates: dict[str, object] = {}
        if location:
            updates["location"] = location
        if support_token:
            updates["support_token"] = support_token
            updates["href"] = f"/matters/{matter.slug}?support={support_token}#support-pane"
        if updates:
            wc = dc_replace(wc, **updates)
    backend._remember_citation(wc)
    return {
        "document_id": wc.document_id,
        "source_name": wc.source_name,
        "location": wc.location,
        "source_version_id": wc.source_version_id,
        "excerpt_digest": wc.excerpt_digest,
    }


def get_evidence_graph(
    backend,
    matter_id: str,
    *,
    entity_id: str = "",
    name_query: str = "",
    page: int = 1,
    document_ids: frozenset[str] | None = None,
) -> Mapping[str, object]:
    """Traverse an entity's saved assertions, aliases, and supporting vs. competing accounts."""
    matter = backend.bench._matter_by_id(matter_id)
    assertion_svc = backend.bench.assertion_service(matter)
    resolved_id = entity_id.strip()
    if not resolved_id and name_query.strip():
        needle = name_query.strip().casefold()
        knowledge = MatterKnowledgeService(assertion_svc)
        offset = 0
        page_size = 100
        while True:
            entities, total = backend._paginate_knowledge_bucket(
                knowledge, matter_id, "entities", offset=offset, limit=page_size,
            )
            for ent in entities:
                hay = " ".join(
                    str(ent.get(k) or "") for k in ("display_name", "canonical_name", "aliases")
                ).casefold()
                if needle in hay:
                    resolved_id = str(ent.get("entity_id") or "")
                    break
            if resolved_id or not entities or (offset + len(entities)) >= total:
                break
            offset += len(entities)
    if not resolved_id:
        return {"found": False, "entity_id": "", "assertions": [], "source_refs": []}
    graph = EvidenceGraphService(assertion_svc)
    try:
        neighborhood = graph.neighborhood(matter_id, backend.actor_id, resolved_id, page=page)
    except (KeyError, ValueError):
        return {"found": False, "entity_id": resolved_id, "assertions": [], "source_refs": []}
    store = backend.bench.source_store(matter)
    source_refs: list[dict[str, object]] = []
    seen_ref_keys: set[tuple[str, str, str]] = set()
    filtered_records: list[dict[str, object]] = []
    for rec in neighborhood.get("records") or ():
        if not isinstance(rec, Mapping):
            continue
        row = dict(rec)
        accounts = list(row.get("accounts") or ())
        if document_ids is not None:
            accounts = [
                acct for acct in accounts
                if isinstance(acct, Mapping) and str(acct.get("document_id") or "") in document_ids
            ]
            if not accounts:
                continue
            row["accounts"] = accounts
            row["scoped_to_document_ids"] = True
            row["scoped_accounts_shown"] = len(accounts)
        for acct in accounts:
            if not isinstance(acct, Mapping) or not acct.get("available"):
                continue
            doc_id = str(acct.get("document_id") or "").strip()
            loc = str(acct.get("location") or "").strip()
            ver = str(acct.get("source_version_id") or "").strip()
            if not doc_id or not loc:
                continue
            ref = register_account_citation(
                backend,
                matter,
                store,
                document_id=doc_id,
                source_name=str(acct.get("source_name") or ""),
                location=loc,
                source_version_id=ver,
                excerpt=str(acct.get("excerpt") or ""),
                excerpt_digest=str(acct.get("excerpt_digest") or ""),
                support_token=str(acct.get("support_token") or ""),
            )
            rkey = (str(ref["document_id"]), str(ref["location"]), str(ref["source_version_id"]))
            if rkey not in seen_ref_keys:
                seen_ref_keys.add(rkey)
                source_refs.append(ref)
        filtered_records.append(row)
    neighborhood = dict(neighborhood)
    neighborhood["records"] = filtered_records
    if document_ids is not None:
        neighborhood["scoped_to_document_ids"] = True
        neighborhood["scoped_records_shown"] = len(filtered_records)
        neighborhood["shown_records"] = len(filtered_records)
    return {
        "found": True,
        "entity_id": resolved_id,
        "neighborhood": neighborhood,
        "source_refs": source_refs,
    }


def list_witness_inconsistencies(
    backend,
    matter_id: str,
    *,
    limit: int = 50,
    document_ids: frozenset[str] | None = None,
) -> Mapping[str, object]:
    """Return deterministic time/place/quantity inconsistencies across attributed assertion accounts."""
    matter = backend.bench._matter_by_id(matter_id)
    assertion_svc = backend.bench.assertion_service(matter)
    svc = WitnessInconsistencyService(assertion_svc.repository, assertion_svc.entities)
    found = svc.find(matter_id, backend.actor_id)
    upstream_not_shown = int(getattr(found, "not_shown", 0) or 0)
    raw_items = list(found.get("inconsistencies") or found.get("items") or ()) if isinstance(found, Mapping) else list(found)
    store = backend.bench.source_store(matter)
    matched_items: list[dict[str, object]] = []
    for raw in raw_items:
        item = asdict(raw) if is_dataclass(raw) else (dict(raw) if isinstance(raw, Mapping) else None)
        if not isinstance(item, Mapping):
            continue
        first = item.get("first")
        second = item.get("second")
        if document_ids is not None:
            if not isinstance(first, Mapping) or not isinstance(second, Mapping):
                continue
            if str(first.get("document_id") or "") not in document_ids or str(second.get("document_id") or "") not in document_ids:
                continue
        matched_items.append(dict(item))
    items = matched_items[:limit]
    slice_omitted = max(0, len(matched_items) - len(items))
    if document_ids is not None:
        total_out = len(matched_items)
        omitted_out = slice_omitted
        has_more_out = slice_omitted > 0
    else:
        total_out = len(matched_items) + upstream_not_shown
        omitted_out = slice_omitted + upstream_not_shown
        has_more_out = omitted_out > 0
    source_refs: list[dict[str, object]] = []
    seen_ref_keys: set[tuple[str, str, str]] = set()
    for item in items:
        for passage in (item.get("first"), item.get("second")):
            if not isinstance(passage, Mapping):
                continue
            doc_id = str(passage.get("document_id") or "").strip()
            loc = str(passage.get("location") or "").strip()
            ver = str(passage.get("source_version_id") or "").strip()
            if not doc_id or not loc:
                continue
            ref = register_account_citation(
                backend,
                matter,
                store,
                document_id=doc_id,
                source_name=str(passage.get("source_name") or ""),
                location=loc,
                source_version_id=ver,
                excerpt=str(passage.get("excerpt") or ""),
                excerpt_digest=str(passage.get("excerpt_digest") or ""),
                support_token=str(passage.get("support_token") or ""),
            )
            rkey = (str(ref["document_id"]), str(ref["location"]), str(ref["source_version_id"]))
            if rkey not in seen_ref_keys:
                seen_ref_keys.add(rkey)
                source_refs.append(ref)
    return {
        "count": len(items),
        "total": total_out,
        "omitted": omitted_out,
        "upstream_not_shown": upstream_not_shown,
        "scoped_coverage_incomplete": document_ids is not None and upstream_not_shown > 0,
        "has_more": has_more_out,
        "inconsistencies": items,
        "source_refs": source_refs,
    }


def audit_missing_references(
    backend,
    matter_id: str,
    *,
    limit: int = 50,
    document_ids: frozenset[str] | None = None,
) -> Mapping[str, object]:
    """Audit Bates references cited in discovery text that do not resolve to any admitted source."""
    matter = backend.bench._matter_by_id(matter_id)
    store = backend.bench.source_store(matter)
    all_docs = list(store.documents.values())
    docs = [d for d in all_docs if d.document_id in document_ids] if document_ids is not None else all_docs
    all_bates_map = backend._document_bates_map(matter_id, [d.document_id for d in all_docs])
    scoped_doc_ids = {d.document_id for d in docs}
    scoped_bates_values = [all_bates_map[d.document_id] for d in docs if all_bates_map.get(d.document_id)]
    other_bates_values = [
        all_bates_map[d.document_id]
        for d in all_docs
        if d.document_id not in scoped_doc_ids and all_bates_map.get(d.document_id)
    ]
    scoped_known_tokens: set[str] = set()
    other_known_tokens: set[str] = set()
    bates_re = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,12})-?([0-9]{4,10})(?![A-Za-z0-9])")
    for doc in all_docs:
        target_set = scoped_known_tokens if doc.document_id in scoped_doc_ids else other_known_tokens
        for raw in (all_bates_map.get(doc.document_id, ""), doc.display_name, doc.relative_path or ""):
            for match in bates_re.findall(raw):
                target_set.add(f"{match[0].upper()}{match[1]}")
    missing_refs: dict[str, dict[str, object]] = {}
    out_of_scope_refs: dict[str, dict[str, object]] = {}
    source_refs: list[dict[str, object]] = []
    seen_ref_keys: set[tuple[str, str]] = set()
    unavailable: list[dict[str, object]] = []
    for doc in docs:
        if doc.state != "ready":
            unavailable.append({
                "document_id": doc.document_id,
                "source_name": doc.display_name,
                "state": doc.state,
                "status_detail": str(getattr(doc, "failure_reason", "") or ""),
            })
            continue
        for page_no, unit in enumerate(doc.iter_parsed_units(), 1):
            for m in bates_re.finditer(unit.text):
                raw_label = m.group(0)
                normalized = f"{m.group(1).upper()}{m.group(2)}"
                if normalized in scoped_known_tokens:
                    continue
                if any(
                    match_bates_span(doc_bates, raw_label, raw_label)[0]
                    or match_bates_span(doc_bates, normalized, normalized)[0]
                    for doc_bates in scoped_bates_values
                ):
                    continue
                admitted_out_of_scope = normalized in other_known_tokens or any(
                    match_bates_span(doc_bates, raw_label, raw_label)[0]
                    or match_bates_span(doc_bates, normalized, normalized)[0]
                    for doc_bates in other_bates_values
                )
                wc = backend._unit_citation(matter, store, doc, page_no, unit)
                backend._remember_citation(wc)
                ref = {
                    "document_id": wc.document_id,
                    "source_name": wc.source_name,
                    "location": wc.location,
                    "source_version_id": wc.source_version_id,
                    "excerpt_digest": wc.excerpt_digest,
                }
                bucket = out_of_scope_refs if admitted_out_of_scope else missing_refs
                entry = bucket.setdefault(
                    normalized,
                    {"normalized_bates": normalized, "cited_as": raw_label, "referenced_in": []},
                )
                refs_list = entry["referenced_in"]
                if isinstance(refs_list, list) and len(refs_list) < 5:
                    refs_list.append(ref)
                rkey = (wc.document_id, wc.location)
                if rkey not in seen_ref_keys and len(source_refs) < 50:
                    seen_ref_keys.add(rkey)
                    source_refs.append(ref)
    ordered_missing = [missing_refs[k] for k in sorted(missing_refs)][:limit]
    ordered_oos = [out_of_scope_refs[k] for k in sorted(out_of_scope_refs)][:limit]
    return {
        "missing_reference_count": len(missing_refs),
        "missing_references": ordered_missing,
        "out_of_scope_reference_count": len(out_of_scope_refs),
        "out_of_scope_references": ordered_oos,
        "unavailable_count": len(unavailable),
        "unavailable_sources": unavailable[:25],
        "source_refs": source_refs,
    }


def cross_reference_entity(
    backend,
    matter_id: str,
    *,
    entity_id: str = "",
    name_query: str = "",
    limit: int = 25,
    offset: int = 0,
    document_ids: frozenset[str] | None = None,
) -> Mapping[str, object]:
    """Sweep an entity and its saved aliases across discovery sources with pagination and exact citations."""
    matter = backend.bench._matter_by_id(matter_id)
    assertion_svc = backend.bench.assertion_service(matter)
    knowledge = MatterKnowledgeService(assertion_svc)
    resolved_entity: Mapping[str, object] | None = None
    needle = name_query.strip().casefold()
    target_id = entity_id.strip()
    ent_offset = 0
    while True:
        entities, total_ents = backend._paginate_knowledge_bucket(
            knowledge, matter_id, "entities", offset=ent_offset, limit=100,
        )
        for ent in entities:
            if target_id and str(ent.get("entity_id") or "") == target_id:
                resolved_entity = ent
                break
            if not target_id and needle:
                hay = " ".join(str(ent.get(k) or "") for k in ("display_name", "canonical_name", "aliases")).casefold()
                if needle in hay:
                    resolved_entity = ent
                    break
        if resolved_entity is not None or not entities or (ent_offset + len(entities)) >= total_ents:
            break
        ent_offset += len(entities)

    terms: list[str] = []
    if resolved_entity is not None:
        for key in ("display_name", "canonical_name"):
            val = str(resolved_entity.get(key) or "").strip()
            if val and val not in terms:
                terms.append(val)
        raw_aliases = resolved_entity.get("aliases")
        if isinstance(raw_aliases, (list, tuple)):
            for alias in raw_aliases:
                val = str(alias or "").strip()
                if val and val not in terms:
                    terms.append(val)
    elif name_query.strip():
        terms.append(name_query.strip())
    if not terms:
        return {
            "found": False, "entity_id": target_id, "terms_searched": [],
            "hits": [], "total": 0, "omitted": 0, "upstream_omitted": 0,
            "excluded_unavailable_count": 0, "has_more": False, "source_refs": [],
        }

    deduped: list[dict[str, object]] = []
    seen_keys: set[tuple[str, str, str]] = set()
    upstream_omitted = 0
    excluded_unavailable_count = 0
    max_per_term = 1_000
    for term in terms:
        literal_query = _encode_exact_literal_query(term)
        if literal_query is None:
            continue
        s_offset = 0
        while s_offset < max_per_term:
            resp = backend.search_discovery(
                matter_id, literal_query, mode="exact", limit=50, offset=s_offset, document_ids=document_ids,
            )
            excluded_unavailable_count = max(
                excluded_unavailable_count, int(getattr(resp, "excluded_unavailable_count", 0) or 0),
            )
            for hit in resp.hits:
                if document_ids is not None and hit.document_id not in document_ids:
                    continue
                key = (hit.document_id, hit.location, hit.source_version_id)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                deduped.append({
                    "matched_term": term,
                    "document_id": hit.document_id,
                    "source_name": hit.source_name,
                    "location": hit.location,
                    "source_version_id": hit.source_version_id,
                    "excerpt_digest": hit.excerpt_digest,
                    "excerpt": hit.excerpt,
                })
            if not resp.hits or not resp.has_more:
                break
            s_offset += len(resp.hits)
            if s_offset >= max_per_term and resp.total_matches > s_offset:
                upstream_omitted += max(0, int(resp.total_matches) - s_offset)
    page_hits = deduped[offset : offset + limit]
    slice_omitted = max(0, len(deduped) - (offset + len(page_hits)))
    omitted = slice_omitted + upstream_omitted
    source_refs = [
        {
            "document_id": h["document_id"],
            "source_name": h["source_name"],
            "location": h["location"],
            "source_version_id": h["source_version_id"],
            "excerpt_digest": h["excerpt_digest"],
        }
        for h in page_hits
    ]
    return {
        "found": resolved_entity is not None or bool(deduped),
        "entity_id": str(resolved_entity.get("entity_id") or "") if resolved_entity is not None else target_id,
        "terms_searched": terms,
        "hits": page_hits,
        "total": len(deduped) + upstream_omitted,
        "omitted": omitted,
        "upstream_omitted": upstream_omitted,
        "excluded_unavailable_count": excluded_unavailable_count,
        "has_more": omitted > 0,
        "source_refs": source_refs,
    }


def _encode_exact_literal_query(term: str) -> str | None:
    """Encode an entity name or alias as an escaped exact-search phrase literal."""
    cleaned = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in str(term or "")).strip()
    if not cleaned or not tokenize_text(cleaned):
        return None
    escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _matches_range_filter(row: Mapping[str, object], decision_filter: str) -> bool:
    filt = decision_filter.strip().casefold()
    state = str(row.get("state") or "").strip().casefold()
    decision = str(row.get("decision") or "").strip().casefold()
    rationale = str(row.get("rationale") or "").strip()
    if filt in {"included", "include"}:
        return state == "processed" and decision == "include"
    if filt in {"excluded", "exclude"}:
        return state == "processed" and decision == "exclude"
    if filt in {"needs_attention", "failed", "invalidated"}:
        return state in {"failed", "invalidated"}
    if filt == "pending":
        return state == "pending"
    return decision == "include" or state in {"failed", "invalidated"} or bool(rationale)


def _read_ledger_range_findings(
    backend,
    matter_id: str,
    run_id: str,
    *,
    decision_filter: str = "",
    document_ids: frozenset[str] | None = None,
) -> list[dict[str, object]]:
    workspace = getattr(getattr(backend, "bench", None), "workspace", None)
    if workspace is None or not (hasattr(workspace, "connection") and hasattr(workspace, "_lock")):
        return []
    ledger = FullTextReviewLedger(workspace)
    if not ledger.enabled(run_id):
        return []
    findings: list[dict[str, object]] = []
    cursor = 0
    while True:
        rows = ledger.rows(matter_id, backend.actor_id, run_id, after=cursor, limit=500)
        if not rows:
            break
        for row in rows:
            cursor = max(cursor, int(row.get("cursor") or 0))
            doc_id = str(row.get("document_id") or "")
            if document_ids is not None and doc_id not in document_ids:
                continue
            if not _matches_range_filter(row, decision_filter):
                continue
            findings.append({
                "document_id": doc_id,
                "source_name": str(row.get("source_name") or ""),
                "location": str(row.get("location") or ""),
                "source_version_id": str(row.get("source_version_id") or ""),
                "excerpt_digest": str(row.get("unit_digest") or ""),
                "unit_ordinal": int(row.get("unit_ordinal") or 0),
                "chunk_ordinal": int(row.get("chunk_ordinal") or 0),
                "state": str(row.get("state") or ""),
                "decision": str(row.get("decision") or ""),
                "rationale": str(row.get("rationale") or ""),
            })
        if len(rows) < 500:
            break
    return findings


def read_full_text_findings(
    backend,
    matter_id: str,
    *,
    run_id: str = "",
    decision_filter: str = "",
    limit: int = 50,
    offset: int = 0,
    document_ids: frozenset[str] | None = None,
) -> Mapping[str, object]:
    """Read saved whole-collection review runs, per-document decisions, range findings, and coverage counts."""
    runs = backend.bench.workspace.review_runs(matter_id, backend.actor_id)
    run_summaries = [
        {
            "run_id": r.run_id,
            "state": r.state,
            "criterion_id": r.criterion_id,
            "snapshot_count": int(r.snapshot_count),
            "reviewed_count": int(r.reviewed_count),
            "included_count": int(r.included_count),
            "excluded_count": int(r.excluded_count),
            "attention_count": int(r.attention_count),
            "created_at": r.created_at,
            "finished_at": r.finished_at or "",
        }
        for r in runs[:25]
    ]
    target_run_id = run_id.strip() or (runs[0].run_id if runs else "")
    if not target_run_id:
        return {
            "runs": [],
            "selected_run_id": "",
            "decisions": [],
            "range_findings": [],
            "range_total": 0,
            "range_omitted": 0,
            "source_refs": [],
            "counts": {},
            "total": 0,
            "omitted": 0,
            "has_more": False,
            "scoped_to_document_ids": document_ids is not None,
        }
    all_matched: list[dict[str, object]] = []
    counts: dict[str, int] = {"pending": 0, "included": 0, "excluded": 0, "needs_attention": 0}
    page_no = 1
    while True:
        page_rec = backend.bench.workspace.review_decisions(
            matter_id, backend.actor_id, target_run_id,
            page=page_no, page_size=100, decision_filter=decision_filter,
        )
        for item in page_rec.items:
            if document_ids is not None and item.document_id not in document_ids:
                continue
            state_key = str(item.machine_decision or "pending")
            counts[state_key] = counts.get(state_key, 0) + 1
            all_matched.append({
                "document_id": item.document_id,
                "source_name": item.source_name,
                "machine_decision": item.machine_decision,
                "human_decision": item.human_decision,
                "rationale": item.rationale,
            })
        if page_no >= int(page_rec.total_pages) or not page_rec.items:
            break
        page_no += 1
    counts["all"] = len(all_matched)
    page_slice = all_matched[offset : offset + limit]
    omitted = max(0, len(all_matched) - (offset + len(page_slice)))

    all_range = _read_ledger_range_findings(
        backend, matter_id, target_run_id, decision_filter=decision_filter, document_ids=document_ids,
    )
    range_slice = all_range[offset : offset + limit]
    range_omitted = max(0, len(all_range) - (offset + len(range_slice)))
    source_refs: list[dict[str, object]] = []
    seen_refs: set[tuple[str, str, str]] = set()
    for rf in range_slice:
        if str(rf.get("state") or "").strip().casefold() == "invalidated":
            continue
        key = (str(rf["document_id"]), str(rf["location"]), str(rf["source_version_id"]))
        if not key[0] or key in seen_refs:
            continue
        seen_refs.add(key)
        source_refs.append({
            "document_id": rf["document_id"],
            "source_name": rf["source_name"],
            "location": rf["location"],
            "source_version_id": rf["source_version_id"],
            "excerpt_digest": rf["excerpt_digest"],
        })
    return {
        "runs": run_summaries,
        "selected_run_id": target_run_id,
        "decisions": page_slice,
        "range_findings": range_slice,
        "range_total": len(all_range),
        "range_omitted": range_omitted,
        "source_refs": source_refs,
        "counts": counts,
        "total": len(all_matched),
        "omitted": omitted,
        "has_more": (omitted > 0) or (range_omitted > 0),
        "scoped_to_document_ids": document_ids is not None,
    }

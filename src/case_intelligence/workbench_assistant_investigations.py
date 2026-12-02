"""Defense investigation backend helpers for WorkbenchToolBackend (graph, inconsistencies, reference audit)."""
from __future__ import annotations

from dataclasses import asdict, is_dataclass, replace as dc_replace
import re
from typing import Mapping

from .case_assistant_tools import match_bates_span
from .evidence_graph import EvidenceGraphService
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
    raw_items = list(found.get("inconsistencies") or found.get("items") or ()) if isinstance(found, Mapping) else list(found)
    store = backend.bench.source_store(matter)
    items: list[dict[str, object]] = []
    source_refs: list[dict[str, object]] = []
    seen_ref_keys: set[tuple[str, str, str]] = set()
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
        items.append(dict(item))
        for passage in (first, second):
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
        if len(items) >= limit:
            break
    return {
        "count": len(items),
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
    docs = list(store.documents.values())
    if document_ids is not None:
        docs = [d for d in docs if d.document_id in document_ids]
    bates_map = backend._document_bates_map(matter_id, [d.document_id for d in docs])
    doc_bates_values = [bates_map[d.document_id] for d in docs if bates_map.get(d.document_id)]
    known_tokens: set[str] = set()
    for doc in docs:
        for raw in (bates_map.get(doc.document_id, ""), doc.display_name, doc.relative_path or ""):
            for match in re.findall(r"\b([A-Za-z]{2,12})-?([0-9]{4,10})\b", raw):
                known_tokens.add(f"{match[0].upper()}{match[1]}")
    bates_re = re.compile(r"\b([A-Za-z]{2,12})-?([0-9]{4,10})\b")
    missing_refs: dict[str, dict[str, object]] = {}
    source_refs: list[dict[str, object]] = []
    seen_ref_keys: set[tuple[str, str]] = set()
    unavailable: list[dict[str, object]] = []
    for doc in docs:
        if doc.state != "ready":
            if doc.state == "failed":
                unavailable.append({
                    "document_id": doc.document_id,
                    "source_name": doc.display_name,
                    "status_detail": str(getattr(doc, "failure_reason", "") or ""),
                })
            continue
        for page_no, unit in enumerate(doc.iter_parsed_units(), 1):
            for m in bates_re.finditer(unit.text):
                raw_label = m.group(0)
                normalized = f"{m.group(1).upper()}{m.group(2)}"
                if normalized in known_tokens:
                    continue
                if any(
                    match_bates_span(doc_bates, raw_label, raw_label)[0]
                    or match_bates_span(doc_bates, normalized, normalized)[0]
                    for doc_bates in doc_bates_values
                ):
                    continue
                wc = backend._unit_citation(matter, store, doc, page_no, unit)
                backend._remember_citation(wc)
                ref = {
                    "document_id": wc.document_id,
                    "source_name": wc.source_name,
                    "location": wc.location,
                    "source_version_id": wc.source_version_id,
                    "excerpt_digest": wc.excerpt_digest,
                }
                entry = missing_refs.setdefault(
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
    ordered = [missing_refs[k] for k in sorted(missing_refs)][:limit]
    return {
        "missing_reference_count": len(missing_refs),
        "missing_references": ordered,
        "unavailable_count": len(unavailable),
        "unavailable_sources": unavailable[:25],
        "source_refs": source_refs,
    }

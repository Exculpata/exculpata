"""Defense investigation backend helpers for WorkbenchToolBackend (graph, inconsistencies, reference audit)."""
from __future__ import annotations

from dataclasses import asdict, replace as dc_replace
import hashlib
from itertools import batched
import re
from typing import Mapping
import unicodedata

from .case_assistant_tools import AssistantAccessError, match_bates_span
from .case_assistant_verification import evidence_text
from .evidence_graph import EvidenceGraphService
from .evidence_clocks import account_clocks
from .exact_search import tokenize_text
from .text_review_repository import FullTextReviewLedger
from .retrieval_candidates import Candidate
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


def _resolve_identity(backend, matter, entity_id, name_query, document_ids):
    """Do not silently bind a partial name or choose one of several equal aliases."""
    target, needle = entity_id.strip(), name_query.strip().casefold()

    def matches(item):
        if target:
            return target == item["entity_id"]
        return needle and any(needle == name.casefold() for name in (item["display_name"], *item["aliases"]))

    matches_page, total = backend._knowledge_rows(matter, "entities", document_ids, 0, 1, matches=matches)
    if total > 1:
        return None, ["Multiple saved identities share this name. Select the intended entity by ID."]
    return (matches_page[0] if matches_page else None), []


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
    selected, gaps = _resolve_identity(backend, matter, entity_id, name_query, document_ids)
    def _empty_scoped_graph():
        return {
            "found": False,
            "entity_id": "",
            "assertions": [],
            "source_refs": [],
            "gaps": gaps,
            "neighborhood": {
                "records": [],
                "scoped_to_document_ids": True,
                "scoped_records_shown": 0,
                "shown_records": 0,
            },
        }

    if document_ids is not None and (not document_ids or (selected is None and not entity_id.strip())):
        return _empty_scoped_graph()
    resolved_id = entity_id.strip() or (selected["entity_id"] if selected else "")
    if not resolved_id:
        return {"found": False, "entity_id": "", "assertions": [], "source_refs": [], "gaps": gaps}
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
            # Keep the upstream totals as omissions. A saved narrative and
            # role labels may incorporate excluded accounts or hidden notes.
            row["record"] = {k: row["record"][k] for k in ("assertion_id", "revision", "status")}
            row["roles"] = []
            row["roles_omitted"] = row["role_total"]
            row["accounts_omitted"] = row["account_total"] - len(accounts)
            for stance, total in row["account_totals"].items():
                row["account_omissions"][stance] = total - sum(a["stance"] == stance for a in accounts)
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
        if selected is None and not filtered_records:
            return _empty_scoped_graph()
        neighborhood["center"] = selected or {"entity_id": resolved_id, "evidence": False}
        neighborhood["records_omitted"] = neighborhood["total_records"] - len(filtered_records)
        neighborhood["scoped_to_document_ids"] = True
        neighborhood["scoped_records_shown"] = len(filtered_records)
        neighborhood["shown_records"] = len(filtered_records)
    return {
        "found": True,
        "entity_id": resolved_id,
        "neighborhood": neighborhood,
        "source_refs": source_refs,
    }


def _live_account_refs(backend, matter, store, items):
    """Resolve only the selected passages. Never invent an account location on a failed lookup."""
    requested = {}
    for item in items:
        for passage in (item["first"], item["second"]):
            pending = requested.setdefault(passage["document_id"], {})
            pending.setdefault(passage["support_token"], []).append(passage)
    source_refs = []
    for doc_id, pending in requested.items():
        doc = store.get(doc_id)
        for ordinal, unit in enumerate(doc.iter_parsed_units(), 1):
            candidate = backend.bench._candidate(matter, doc, unit, ordinal)
            matches = backend.bench._support_tokens(candidate).intersection(pending)
            if not matches:
                continue
            wc = backend._unit_citation(matter, store, doc, ordinal, unit)
            if hashlib.sha256(unit.text.encode()).hexdigest() != wc.excerpt_digest:
                raise ValueError("The account passage changed during the comparison.")
            ref = dict(document_id=wc.document_id, source_name=wc.source_name, location=wc.location,
                       source_version_id=wc.source_version_id, excerpt_digest=wc.excerpt_digest)
            for token in matches:
                for row in pending.pop(token):
                    if any(key in row and row[key] != value for key, value in ref.items()):
                        raise ValueError("The account changed during the comparison.")
                    row.update(ref)
                    row["support_token"] = wc.support_token
            backend._remember_citation(wc)
            source_refs.append(ref)
            if not pending:
                break
        if pending:
            raise ValueError("The cited passage is no longer current.")
        backend.verify_original(matter.matter_id, doc_id)
    return source_refs


def list_witness_inconsistencies(
    backend,
    matter_id: str,
    *,
    limit: int = 50, offset: int = 0, linked_tokens=None,
    document_ids: frozenset[str] | None = None,
) -> Mapping[str, object]:
    """Compare only current, scoped accounts attached to the same event."""
    if not backend.authorize(matter_id, backend.actor_id):
        raise AssistantAccessError("Matter access denied.")
    matter = backend.bench._matter_by_id(matter_id)
    assertion_svc = backend.bench.assertion_service(matter)
    store = backend.bench.source_store(matter)
    verified = {}

    def current(doc_id):
        if doc_id not in verified:
            try:
                backend.verify_original(matter_id, doc_id)
                verified[doc_id] = True
            except AssistantAccessError:
                raise
            except (ValueError, OSError, KeyError):
                verified[doc_id] = False
        return verified[doc_id]

    with store.mutation_guard():
        svc = WitnessInconsistencyService(
            assertion_svc.repository, assertion_svc.entities, verify_source=current, evidence_filter=evidence_text,
        )
        found = svc.find(matter_id, backend.actor_id, offset=offset, linked_tokens=linked_tokens, document_ids=document_ids)
        items = [asdict(raw) for raw in found[:limit]]
        source_refs = _live_account_refs(backend, matter, store, items)
        if not backend.authorize(matter_id, backend.actor_id):
            raise AssistantAccessError("Matter access denied.")
    upstream_not_shown = found.not_shown
    omitted_out = len(found) - len(items) + upstream_not_shown
    total_out = found.total
    has_more_out = omitted_out > 0
    for item in items:
        comparison = account_clocks(item)
        if comparison:
            item["note"] += " " + comparison.detail
            item["receipt"] = asdict(comparison.receipt) if comparison.receipt else None
    return {
        "offset": offset,
        "count": len(items),
        "total": total_out,
        "omitted": omitted_out,
        "upstream_not_shown": upstream_not_shown,
        "scoped_coverage_incomplete": document_ids is not None and upstream_not_shown > 0,
        "has_more": has_more_out,
        "inconsistencies": items,
        "source_refs": source_refs,
    }


BATES_REFERENCE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,12})-?([0-9]{4,10})(?![A-Za-z0-9])")


class BatesLabels:
    """Resolve production labels and file metadata identically in live and offline audits."""

    def __init__(self):
        self.tokens = set()
        self.ranges = []

    def add(self, display_name, relative_path, bates):
        if bates:
            self.ranges.append(bates)
        for raw in (bates or "", display_name, relative_path or ""):
            for prefix, number in BATES_REFERENCE.findall(raw):
                self.tokens.add(f"{prefix.upper()}{number}")

    def contains(self, raw_label, normalized):
        return normalized in self.tokens or any(
            match_bates_span(span, raw_label, raw_label)[0] or match_bates_span(span, normalized, normalized)[0]
            for span in self.ranges
        )


def _reference_groups(store, document_ids, admitted, outside, excluded):
    """Sorted distinct labels with bounded memory, revisiting units only on overflow.

    Compact positions are sufficient until we know a label falls on the requested
    page. The notebook accepts twelve displayed references per saved item.
    """
    block = 4096
    after = None
    while True:
        groups = {}
        through = None
        for doc in store.documents.values():
            if doc.state != "ready" or doc.document_id in excluded:
                continue
            if document_ids is not None and doc.document_id not in document_ids:
                continue
            for ordinal, unit in enumerate(doc.iter_parsed_units(), 1):
                position = (doc.document_id, ordinal)
                for match in BATES_REFERENCE.finditer(unit.text):
                    raw = match.group()
                    label = match[1].upper() + match[2]
                    if admitted.contains(raw, label):
                        continue
                    key = (label, outside.contains(raw, label))
                    if (after and key <= after) or (through and key > through):
                        continue
                    if key not in groups:
                        groups[key] = dict(cited_as=raw, positions=[], last=None, location_count=0)
                    entry = groups[key]
                    if entry["last"] != position:
                        entry["last"] = position
                        entry["location_count"] += 1
                        if len(entry["positions"]) < 12:
                            entry["positions"].append(position)
                    if len(groups) >= 2 * block:
                        ordered = sorted(groups)[:block]
                        through = ordered[-1]
                        groups = {k: groups[k] for k in ordered}
        for key in sorted(groups):
            yield key, groups[key]
        if through is None:
            break
        after = through


def audit_missing_references(
    backend,
    matter_id: str,
    *,
    limit: int = 50, offset: int = 0,
    document_ids: frozenset[str] | None = None,
    changed_sources: set[str] | None = None,
) -> Mapping[str, object]:
    """Page the exact distinct labels. Only selected sources contribute text and citations."""
    if not backend.authorize(matter_id, backend.actor_id):
        raise AssistantAccessError("Matter access denied.")
    matter = backend.bench._matter_by_id(matter_id)
    store = backend.bench.source_store(matter)
    admitted, outside = BatesLabels(), BatesLabels()
    missing, elsewhere, unavailable = [], [], []
    totals = [0, 0]
    unavailable_count = 0
    excluded = set()
    positions = {}
    with store.mutation_guard():
        for batch in batched(store.documents.values(), 200):
            labels = backend._document_bates_map(matter_id, [doc.document_id for doc in batch])
            for doc in batch:
                selected = document_ids is None or doc.document_id in document_ids
                target = admitted if selected else outside
                target.add(doc.display_name, doc.relative_path, labels.get(doc.document_id, ""))
                if not selected:
                    continue
                status = doc.state
                if status == "ready":
                    try:
                        backend.verify_original(matter_id, doc.document_id)
                        continue
                    except AssistantAccessError:
                        raise
                    except (ValueError, OSError, KeyError):
                        status = "changed or unavailable"
                        excluded.add(doc.document_id)
                if offset <= unavailable_count < offset + limit:
                    unavailable.append(dict(document_id=doc.document_id, source_name=doc.display_name,
                                            state=status, status_detail=doc.message))
                unavailable_count += 1
        if changed_sources is not None:
            changed_sources.update(excluded)
        first_witness = None
        for (label, other), entry in _reference_groups(store, document_ids, admitted, outside, excluded):
            if first_witness is None:
                first_witness = entry["positions"][0]
            if offset <= totals[other] < offset + limit:
                refs = []
                target = elsewhere if other else missing
                target.append(dict(normalized_bates=label, cited_as=entry["cited_as"], referenced_in=refs,
                                   location_count=entry["location_count"]))
                for doc_id, ordinal in entry["positions"]:
                    positions.setdefault(doc_id, {}).setdefault(ordinal, []).append(refs)
            totals[other] += 1
        # A page beyond the last label still makes a claim about the global counts.
        if first_witness and not positions:
            doc_id, ordinal = first_witness
            positions[doc_id] = {ordinal: []}
        source_refs = []
        for doc_id, requested in positions.items():
            doc = store.get(doc_id)
            backend.verify_original(matter_id, doc_id)
            for ordinal, unit in enumerate(doc.iter_parsed_units(), 1):
                if ordinal not in requested:
                    continue
                wc = backend._unit_citation(matter, store, doc, ordinal, unit)
                backend._remember_citation(wc)
                ref = dict(document_id=wc.document_id, source_name=wc.source_name, location=wc.location,
                           source_version_id=wc.source_version_id, excerpt_digest=wc.excerpt_digest,
                           support_token=wc.support_token)
                for links in requested.pop(ordinal):
                    links.append(ref)
                source_refs.append(ref)
                if not requested:
                    break
            if requested:
                raise ValueError("A reference passage changed during the audit.")
        if not backend.authorize(matter_id, backend.actor_id):
            raise AssistantAccessError("Matter access denied.")
    return {
        "missing_reference_count": totals[0], "missing_references": missing,
        "out_of_scope_reference_count": totals[1], "out_of_scope_references": elsewhere,
        "unavailable_count": unavailable_count, "unavailable_sources": unavailable,
        "offset": offset, "has_more": max(*totals, unavailable_count) > offset + limit,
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
    target_id = entity_id.strip()
    resolved_entity, gaps = _resolve_identity(backend, matter, entity_id, name_query, document_ids)
    terms: list[str] = []
    if resolved_entity is not None:
        terms = list(dict.fromkeys((resolved_entity["name"], *resolved_entity["aliases"])))
    elif name_query.strip() and not target_id:
        # An ambiguous user term can still be searched literally.
        terms.append(name_query.strip())
    if not terms:
        return {
            "found": False, "entity_id": target_id, "terms_searched": [], "gaps": gaps,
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
        "terms_searched": terms, "gaps": gaps,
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


def document_bates_map(bench, matter_id: str, doc_ids) -> dict[str, str]:
    connection = getattr(bench.workspace, "connection", None)
    lock = getattr(bench.workspace, "_lock", None)
    if connection is None or lock is None or not doc_ids:
        return {}
    from .modules import ModuleDatabase
    from .modules.discovery_review.identifiers import IdentifierRepository
    from .modules.discovery_review.production import ProductionRepository

    db = ModuleDatabase(connection, lock)
    repo = ProductionRepository(db)
    store = bench.source_store(bench._matter_by_id(matter_id))
    labels = repo.document_bates_ranges(matter_id, doc_ids, store=store)
    assigned = IdentifierRepository(db, bench.workspace.membership).read(matter_id)
    for doc_id in doc_ids:
        if doc_id not in labels and doc_id in assigned and repo.document_status(matter_id, doc_id) == "complete":
            labels[doc_id] = f"Team ID: {assigned[doc_id]}"
    return labels

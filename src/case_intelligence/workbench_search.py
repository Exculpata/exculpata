"""App-shell helpers wiring evidence-first discovery search and bounded answer compaction into Workbench."""
from __future__ import annotations

from dataclasses import asdict, replace
import logging
import os
from typing import Callable, Mapping, Sequence
from urllib.parse import urlencode

from fastapi import HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse

from .answer_jobs import AnswerResult
from .answer_payload_budget import compact_answer_payload, deduplicate_leads
from .answer_queries import MAX_SEARCH_CHARS
from .extended_extract import extract_email_attachments
from .matter_search import SearchBudget
from .upload_contracts import EMAIL_MEDIA_TYPES
from .hybrid_retrieval import DeterministicEmbeddingAdapter
from .store_records import MatterRecord, WorkspaceProblem

LOGGER = logging.getLogger(__name__)


def _query_url(path: str, **params: object) -> str:
    items = [(key, str(value)) for key, value in params.items() if value not in (None, "")]
    return f"{path}?{urlencode(items)}" if items else path


def local_semantic_embedder(bench, matter: MatterRecord):
    """Return an already-configured local semantic embedder when enabled, else (None, '')."""
    try:
        retriever = bench._retriever(matter)
        embedder = getattr(retriever, "embedder", None)
        if (
            embedder is not None
            and getattr(embedder, "available", False)
            and not isinstance(embedder, DeterministicEmbeddingAdapter)
        ):
            name = getattr(embedder, "_model_name", "") or type(embedder).__name__
            if name not in {"HashEmbedding", "SyntheticEmbedding", "DeterministicEmbeddingAdapter"}:
                return embedder, str(name)
    except Exception as exc:
        LOGGER.debug("Local semantic embedder probe skipped (%s)", type(exc).__name__)
    return None, ""


def run_evidence_search(
    bench,
    matter: MatterRecord,
    query: str,
    *,
    limit: int = 25,
    max_subqueries: int = 4,
    document_ids: frozenset[str] | None = None,
    conversation_id: str = "",
    retrieval_mode: str | None = None,
    return_to: str = "",
):
    """Run local-first evidence search returning ranked leads, sub-queries, and explicit coverage."""
    value = " ".join((query or "").split()).strip()
    if len(value) > MAX_SEARCH_CHARS:
        raise WorkspaceProblem("Search is too long.")
    store = bench.source_store(matter)
    fingerprint = bench.workspace.source_availability_fingerprint(matter.matter_id)
    embedder, embedder_key = (None, "")
    requested_mode = (
        retrieval_mode
        or os.getenv("CASE_INTELLIGENCE_SEARCH_MODE", "").strip().casefold()
        or "exact_fts"
    )
    if requested_mode in {"hybrid", "semantic"}:
        embedder, embedder_key = local_semantic_embedder(bench, matter)
        effective_mode = requested_mode if embedder is not None else "exact_fts"
    else:
        effective_mode = "exact_fts"

    unit_cache: dict[tuple[str, int], object] = {}

    def _enrich(passage, lead):
        if lead.attachment_name:
            # Attachment passages do not share the parent email header unit's support identity;
            # verify the parent email version still matches under mutation_guard before returning the lead.
            with store.mutation_guard():
                try:
                    doc = store.get(passage.document_id)
                except KeyError:
                    return None
                if doc.version_id != passage.source_version_id:
                    return None
            open_href = _query_url(
                f"/matters/{matter.slug}/sources/{lead.action_token}",
                attachment=lead.attachment_name,
                attachment_part=lead.attachment_part_index or None,
                q=lead.find_hint,
                entity_return_to=return_to,
            )
            bates = ""
            try:
                from .modules.discovery_review.production.repository import document_bates_label

                ws = getattr(bench, "workspace", None)
                bates = document_bates_label(
                    getattr(ws, "connection", None),
                    getattr(ws, "_lock", None),
                    matter.matter_id,
                    passage.document_id,
                    store=store,
                )
            except Exception as exc:
                LOGGER.debug("Attachment Bates lookup skipped (%s)", type(exc).__name__)
            return replace(
                lead,
                support_token="",
                open_href=open_href,
                support_href="",
                bates_label=bates,
            )

        cache_key = (passage.document_id, passage.unit_ordinal)
        wc = None
        with store.mutation_guard():
            try:
                doc = store.get(passage.document_id)
                units = doc.parsed_units()
                unit = units[passage.unit_ordinal - 1]
            except (KeyError, IndexError):
                return None
            if (
                doc.version_id != passage.source_version_id
                or unit.number != passage.page_number
                or unit.excerpt_digest != passage.excerpt_digest
            ):
                return None
            cached = unit_cache.get(cache_key)
            if cached is not None and cached[0] == (doc.version_id, unit.number, unit.excerpt_digest):
                wc = cached[1]
            else:
                cand = bench._candidate(matter, doc, unit, passage.unit_ordinal)
                wc = bench._citation(matter, cand, store=store)
                unit_cache[cache_key] = ((doc.version_id, unit.number, unit.excerpt_digest), wc)
        token = getattr(wc, "support_token", "") if wc is not None else ""
        bates = getattr(wc, "bates_label", "") if wc is not None else ""
        support_href = (
            _query_url(
                f"/matters/{matter.slug}",
                support=token,
                conversation=conversation_id,
                play="1" if lead.evidence_kind == "transcript" else "",
                entity_return_to=return_to,
            ) + "#support-pane"
            if token
            else ""
        )
        open_href = _query_url(
            f"/matters/{matter.slug}/sources/{lead.action_token}",
            unit=str(lead.unit_ordinal),
            q=lead.find_hint,
            entity_return_to=return_to,
        )
        return replace(
            lead,
            support_token=token,
            open_href=open_href,
            support_href=support_href,
            bates_label=bates,
        )

    return bench.matter_search.search(
        matter.matter_id,
        store,
        value,
        budget=SearchBudget(
            max_subqueries=min(max(int(max_subqueries), 1), 6),
            max_results=min(max(int(limit), 1), 50),
        ),
        document_ids=document_ids,
        fingerprint=fingerprint,
        retrieval_mode=effective_mode,
        embedder=embedder,
        embedder_key=embedder_key,
        enrich_lead=_enrich,
    )


def build_evidence_search_payload(
    bench,
    matter: MatterRecord,
    query: str,
    *,
    limit: int = 25,
    document_ids: frozenset[str] | None = None,
    conversation_id: str = "",
) -> tuple[list[dict[str, object]], dict[str, object], list[dict[str, object]], list[object]]:
    """Serialize bounded evidence-first search leads, coverage, sub-queries, and unit citations."""
    result = run_evidence_search(
        bench,
        matter,
        query[:MAX_SEARCH_CHARS],
        limit=limit,
        document_ids=document_ids,
        conversation_id=conversation_id,
    )
    store = bench.source_store(matter)
    lead_rows: list[dict[str, object]] = []
    lead_citations: list[object] = []
    seen_wc: set[str] = set()
    for lead in result.leads:
        wc = None
        if lead.support_token and not lead.attachment_name:
            with store.mutation_guard():
                try:
                    doc = store.get(lead.document_id)
                    unit = doc.parsed_units()[lead.unit_ordinal - 1]
                except (KeyError, IndexError):
                    continue
                if (
                    doc.version_id != lead.source_version_id
                    or unit.number != lead.page_number
                    or unit.excerpt_digest != lead.excerpt_digest
                ):
                    continue
                wc = bench._citation(
                    matter, bench._candidate(matter, doc, unit, lead.unit_ordinal), store=store
                )
        row: dict[str, object] = {
            "rank": len(lead_rows) + 1,
            "document_id": lead.document_id,
            "source_version_id": lead.source_version_id,
            "source_name": lead.source_name,
            "location": lead.location,
            "excerpt": lead.excerpt,
            "href": lead.open_href or lead.support_href,
            "open_href": lead.open_href,
            "support_href": lead.support_href,
            "excerpt_digest": lead.excerpt_digest,
            "chunk_id": f"chunk-{lead.unit_ordinal}",
            "unit_number": lead.page_number,
            "evidence_kind": lead.evidence_kind,
            "bates_label": lead.bates_label,
            "attachment_name": lead.attachment_name,
            "matched_signals": list(lead.matched_signals),
        }
        if lead.attachment_part_index:
            row["attachment_part_index"] = lead.attachment_part_index
        if wc is not None:
            row["unit_support_token"] = wc.support_token
            if wc.support_token not in seen_wc:
                seen_wc.add(wc.support_token)
                lead_citations.append(wc)
        lead_rows.append(row)
    cov = result.coverage
    coverage_dict: dict[str, object] = {
        "outcome": result.outcome,
        "notice": result.notice,
        "searched_source_count": cov.searched_source_count,
        "total_source_count": cov.total_source_count,
        "searched_passage_count": cov.searched_passage_count,
        "extracted_attachment_count": cov.extracted_attachment_count,
        "indexed_row_count": cov.indexed_row_count,
        "unsearched_items": [asdict(u) for u in cov.unsearched_items[:20]],
        "unsearched_count": len(cov.unsearched_items),
        "truncated_items": list(cov.truncated_items[:10]),
        "subqueries_executed": cov.subqueries_executed,
        "subquery_budget": cov.subquery_budget,
        "results_returned": cov.results_returned,
        "total_candidate_matches": cov.total_candidate_matches,
        "results_capped": cov.results_capped,
        "time_budget_hit": cov.time_budget_hit,
        "retrieval_mode": cov.retrieval_mode,
        "semantic_active": cov.semantic_active,
        "elapsed_ms": result.elapsed_ms,
    }
    subqueries = [asdict(sq) for sq in result.subqueries[:6]]
    return lead_rows, coverage_dict, subqueries, lead_citations


def resolve_email_attachment_for_review(
    bench,
    matter: MatterRecord,
    document,
    attachment: object,
    attachment_part: object = 0,
):
    """Safely resolve a named email attachment from a digest-verified .eml file."""
    att_name = attachment.strip() if isinstance(attachment, str) else ""
    if not att_name or document.media_type not in EMAIL_MEDIA_TYPES or not document.stored_name:
        return None
    part_idx = (
        attachment_part
        if isinstance(attachment_part, int) and not isinstance(attachment_part, bool) and attachment_part > 0
        else 0
    )
    try:
        verified_eml = bench.source_store(matter).source_path(document.document_id, verify_digest=True)
        att_extraction = extract_email_attachments(verified_eml)
        if part_idx > 0:
            return next(
                (
                    item
                    for item in att_extraction.attachments
                    if item.part_index == part_idx and item.filename == att_name
                ),
                None,
            )
        exact = next(
            (item for item in att_extraction.attachments if item.filename == att_name),
            None,
        )
        if exact is not None:
            return exact
        target_att = att_name.casefold()
        return next(
            (item for item in att_extraction.attachments if item.filename.casefold() == target_att),
            None,
        )
    except Exception as exc:
        LOGGER.debug("Email attachment preview unavailable (%s)", type(exc).__name__)
        return None


def safe_evidence_search_payload(
    bench,
    matter: MatterRecord,
    question: str,
    *,
    document_ids: frozenset[str] | None = None,
    conversation_id: str = "",
) -> tuple[list[dict[str, object]], dict[str, object] | None, list[dict[str, object]], list[object]]:
    """Run evidence search payload helper, returning empty leads if search fails."""
    if not hasattr(bench, "evidence_search_payload"):
        return [], None, [], []
    try:
        return bench.evidence_search_payload(
            matter,
            question,
            document_ids=document_ids,
            conversation_id=conversation_id,
        )
    except Exception as exc:
        LOGGER.debug("Pre-synthesis evidence search skipped (%s)", type(exc).__name__)
        return [], None, [], []


def attach_leads_and_compact(
    bench,
    payload: dict[str, object],
    raw_content: str,
    *,
    supported: bool,
    search_leads: Sequence[Mapping[str, object]] = (),
    search_coverage: Mapping[str, object] | None = None,
    search_subqueries: Sequence[Mapping[str, object]] = (),
    lead_citations: Sequence[object] = (),
) -> tuple[str, dict[str, object]]:
    """Attach deduplicated leads/coverage to an answer payload and compact within the 100k cap."""
    deduped_leads = deduplicate_leads(search_leads)
    if deduped_leads:
        payload["search_leads"] = deduped_leads
        if not supported and not payload.get("source_matches") and lead_citations:
            payload["source_matches"] = [
                bench._saved_answer_citation_payload(wc) for wc in lead_citations[:25]
            ]
    if search_coverage is not None:
        payload["search_coverage"] = dict(search_coverage)
    if search_subqueries:
        payload["search_subqueries"] = [dict(sq) for sq in search_subqueries[:6]]
    safe_content, compacted_payload, _ = compact_answer_payload(
        raw_content,
        payload,
        fallback_leads=deduped_leads,
        fallback_coverage=search_coverage,
        fallback_subqueries=search_subqueries,
    )
    return safe_content, compacted_payload


def build_unavailable_leads_answer(
    bench,
    lead_rows: Sequence[Mapping[str, object]],
    search_coverage: Mapping[str, object] | None,
    search_subqueries: Sequence[Mapping[str, object]],
    lead_citations: Sequence[object],
    fingerprint: str,
) -> AnswerResult:
    """Persist retrieved leads cleanly when model synthesis times out or is unavailable."""
    fallback_notice = (
        "Model synthesis did not complete (the model timed out or was unavailable). "
        "Retrieved search leads and source links are preserved below for direct review."
    )
    deduped = deduplicate_leads(lead_rows)
    fallback_payload: dict[str, object] = {
        "kind": "not-supported",
        "answerable": False,
        "model_called": True,
        "introduction": fallback_notice,
        "claims": [],
        "limitation": None,
        "missing_information": fallback_notice,
        "search_leads": deduped,
        "source_matches": [bench._saved_answer_citation_payload(wc) for wc in lead_citations[:25]],
    }
    if search_coverage is not None:
        fallback_payload["search_coverage"] = dict(search_coverage)
    if search_subqueries:
        fallback_payload["search_subqueries"] = [dict(sq) for sq in search_subqueries[:6]]
    safe_content, compacted_payload, _ = compact_answer_payload(
        fallback_notice,
        fallback_payload,
        fallback_leads=deduped,
        fallback_coverage=search_coverage,
        fallback_subqueries=search_subqueries,
    )
    return AnswerResult(
        safe_content,
        compacted_payload,
        tuple(lead_citations[:25]),
        retrieval_source_fingerprint=fingerprint,
    )


def register_evidence_search_route(
    app,
    *,
    bench,
    auth_context: Callable[[Request], object],
    authorized_matter: Callable[[Request, str], MatterRecord],
    matter_readiness_projection: Callable[[MatterRecord], Mapping[str, object]],
    audit: Callable[..., None],
) -> None:
    """Register the authorized GET /matters/{slug}/search evidence-first search route."""

    @app.get("/matters/{slug}/search")
    def matter_evidence_search(
        request: Request,
        slug: str,
        q: str = Query("", max_length=MAX_SEARCH_CHARS),
        limit: int = Query(25, ge=1, le=50),
        source_set: str = Query("", max_length=80),
        retrieval_mode: str = Query("", pattern="^(|auto|exact_fts|semantic|hybrid)$"),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            readiness = matter_readiness_projection(matter)
            scoped_ids = (
                bench.workspace.source_set_document_ids(matter.matter_id, source_set)
                if source_set
                else None
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter or source set not found") from exc
        if "application/json" not in request.headers.get("accept", ""):
            dest = _query_url(f"/matters/{slug}", mode="search", q=q, source_set=source_set)
            return RedirectResponse(dest, status_code=303)
        if not readiness["can_query"]:
            raise HTTPException(409, f"{readiness['headline']}. {readiness['guidance']}")
        if not q.strip():
            raise HTTPException(400, "Enter a search query.")
        try:
            result = bench.evidence_search(
                matter,
                q,
                limit=limit,
                document_ids=scoped_ids,
                retrieval_mode=retrieval_mode or None,
            )
        except WorkspaceProblem as exc:
            raise HTTPException(400, str(exc)) from exc
        audit(
            request,
            "search.evidence_run",
            "success",
            context=context,
            matter=matter,
            details={
                "result_count": len(result.leads),
                "capped": bool(result.coverage.results_capped),
            },
        )
        return JSONResponse({
            "matter_id": matter.matter_id,
            "query": result.query,
            "outcome": result.outcome,
            "notice": result.notice,
            "elapsed_ms": result.elapsed_ms,
            "leads": [
                {k: v for k, v in asdict(lead).items() if k != "full_text"}
                for lead in result.leads
            ],
            "subqueries": [asdict(sq) for sq in result.subqueries],
            "unmatched_clauses": list(result.unmatched_clauses),
            "unsearched_clauses": list(result.unsearched_clauses),
            "coverage": asdict(result.coverage),
        })


def run_legacy_search(
    bench,
    matter: MatterRecord,
    query: str,
    *,
    limit: int = 12,
    stage_callback: Callable[[str], None] | None = None,
    document_ids: frozenset[str] | None = None,
    retrieval_unavailable_exc: type[Exception],
):
    value = " ".join((query or "").split()).strip()
    if not value:
        return ()
    if len(value) > MAX_SEARCH_CHARS:
        raise WorkspaceProblem("Search is too long.")
    try:
        candidates = bench._retriever(matter, document_ids).search(
            matter.matter_id, value, limit=limit, stage_callback=stage_callback,
        )
    except Exception as exc:
        raise retrieval_unavailable_exc("matter search could not run") from exc
    if not bench._validate_candidates(matter, candidates):
        raise retrieval_unavailable_exc("matter search returned invalid support")
    return tuple(bench._citation(matter, item) for item in candidates)


def run_workspace_search_step(
    *,
    request: Request,
    bench,
    matter: MatterRecord,
    q: str,
    mode: str,
    action_error: str,
    readiness: Mapping[str, object],
    selected_source_set_id: str,
    conversation_id: str,
    retrieval_unavailable_exc: type[Exception],
):
    if not q.strip():
        return mode, action_error, None, "", None
    if not readiness["can_query"]:
        return "search", f"{readiness['headline']}. {readiness['guidance']}", None, "not_ready", {"state": str(readiness["state"])}
    try:
        scoped_ids = (
            bench.workspace.source_set_document_ids(matter.matter_id, selected_source_set_id)
            if selected_source_set_id
            else None
        )
        return_here = request.url.path + ("?" + request.url.query if request.url.query else "") + "#search-results"
        evidence_search_result = bench.evidence_search(
            matter, q, limit=25, document_ids=scoped_ids,
            conversation_id=conversation_id, return_to=return_here,
        )
        return "search", action_error, evidence_search_result, "success", {"result_count": len(evidence_search_result.leads)}
    except (retrieval_unavailable_exc, WorkspaceProblem):
        return mode, "Search could not run. Your sources are still saved; try again in a moment.", None, "error", None


def assistant_max_turns(client: object | None = None) -> int:
    """Return bounded investigative turn budget (18 default for hosted cloud APIs, 12 for local)."""
    raw = os.getenv("CASE_INTELLIGENCE_ASSISTANT_MAX_TURNS", "").strip()
    if raw:
        try:
            return min(max(int(raw), 4), 32)
        except ValueError:
            pass
    return 18 if getattr(client, "schema_server", "") in {"openai", "anthropic", "gemini"} else 12


def assistant_max_calls(client: object | None = None) -> int:
    """Return bounded tool-call budget (80 default for hosted cloud APIs, 40 for local)."""
    raw = os.getenv("CASE_INTELLIGENCE_ASSISTANT_MAX_CALLS", "").strip()
    if raw:
        try:
            return min(max(int(raw), 10), 120)
        except ValueError:
            pass
    return 80 if getattr(client, "schema_server", "") in {"openai", "anthropic", "gemini"} else 40


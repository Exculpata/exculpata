"""Search routes for the local review workspace."""
from __future__ import annotations

import threading
import uuid
from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from .answer_queries import MAX_SEARCH_CHARS
from .exact_search import QuerySyntaxError, parse_indexed_query
from .exact_search_results import ExactSearchChanged, ExactSearchUnavailable, build_search_query
from .retrieval_input import RetrievalUnavailable
from .store_records import MatterRecord


def install_search_routes(
    app, *, WorkbenchCitation, _query_url, _source_coverage, answer_projection, audit,
    auth_context, authorized_matter, base_context, bench, matter_readiness_projection,
    media_activity_projection, templates,
):
    exact_search_active: set[str] = set()
    exact_search_admission_lock = threading.Lock()

    def exact_search_matter(request: Request, slug: str) -> MatterRecord:
        # Membership storage can block; use FastAPI's short synchronous
        # dependency dispatch rather than blocking the async event loop.
        return authorized_matter(request, slug)

    def prepare_exact_search(
        request: Request, slug: str,
        q: str = Query("", max_length=512),
        words: str = Query("", max_length=512),
        phrase: str = Query("", max_length=512),
        exclude: str = Query("", max_length=512),
        proximity_first: str = Query("", max_length=256),
        proximity_second: str = Query("", max_length=256),
        proximity_gap: str = Query("5", max_length=3),
        proximity_order: str = Query("either", max_length=10),
        search: bool = Query(False), advanced: bool = Query(False), case_sensitive: bool = Query(False),
        source_set: str = Query("", max_length=80), collection: str = Query("", max_length=80),
        page: int = Query(1, ge=1), page_size: int = Query(25), fingerprint: str = Query("", max_length=64),
        matter: MatterRecord = Depends(exact_search_matter),
    ):
        # Resolve typed controls and scope before deciding whether this request
        # needs expensive scan admission. Storage reads stay off the event loop.
        form = {name: value for name, value in locals().items() if name not in {"request", "matter", "slug"}}
        effective_query = None
        error, status = "", 200
        using_expression = advanced or bool(q.strip() and not search)
        try:
            if source_set:
                bench.workspace.source_set(matter.matter_id, source_set)
            if collection:
                bench.workspace.source_collection(matter.matter_id, collection)
            if page_size not in {25, 50, 100}:
                raise ValueError("Choose a positive page and a page size of 25, 50, or 100.")
            if search or any(value.strip() for value in (q, words, phrase, exclude, proximity_first, proximity_second)):
                query = q if using_expression else ""
                if not query.strip() or any(value.strip() for value in (phrase, exclude, proximity_first, proximity_second)):
                    refinements = build_search_query("" if using_expression else words, phrase, exclude,
                        proximity_first=proximity_first, proximity_second=proximity_second,
                        proximity_gap=proximity_gap, proximity_order=proximity_order, case_sensitive=case_sensitive)
                    query = f"({query}) AND {refinements}" if query.strip() else refinements
                parse_indexed_query(query, case_sensitive=case_sensitive)
                effective_query = query
        except KeyError as exc:
            raise HTTPException(404, "Search scope not found") from exc
        except QuerySyntaxError as exc:
            error = str(exc) if using_expression else "Use fewer words or a shorter phrase, then search again."
            status = 400
        except ValueError as exc:
            error, status = str(exc), 400
        return matter, form, effective_query, using_expression, error, status

    async def exact_search_admission(prepared=Depends(prepare_exact_search)):
        matter, _, query, _, _, _ = prepared
        if query is None:
            yield prepared
            return
        # Only validated scans claim a slot, before their worker is dispatched.
        with exact_search_admission_lock:
            if matter.matter_id in exact_search_active or len(exact_search_active) >= 4:
                raise HTTPException(429, "Search is busy. Please try again shortly.",
                                    headers={"Retry-After": "1"})
            exact_search_active.add(matter.matter_id)
        try:
            yield prepared
        finally:
            with exact_search_admission_lock:
                exact_search_active.discard(matter.matter_id)

    @app.get("/matters/{slug}/exact-search", response_class=HTMLResponse)
    def exact_search_page(request: Request, slug: str, prepared=Depends(exact_search_admission)):
        matter, form, effective_query, using_expression, action_error, status = prepared
        q = form["q"]
        words = form["words"]
        phrase = form["phrase"]
        exclude = form["exclude"]
        proximity_first = form["proximity_first"]
        proximity_second = form["proximity_second"]
        proximity_gap = form["proximity_gap"]
        proximity_order = form["proximity_order"]
        source_set = form["source_set"]
        collection = form["collection"]
        page = form["page"]
        page_size = form["page_size"]
        fingerprint = form["fingerprint"]
        case_sensitive = form["case_sensitive"]
        results = None
        try:
            if effective_query is not None:
                results = bench.exact_search(matter, effective_query, source_set_id=source_set,
                    collection_id=collection, page=page, page_size=page_size,
                    expected_fingerprint=fingerprint, case_sensitive=case_sensitive,
                    authorize=request.state.matter_delivery_allowed,
                    ephemeral=bool(getattr(request.state, "administrator_matter_override", "")))
        except PermissionError as exc:
            raise HTTPException(404, "Matter not found") from exc
        except KeyError as exc:
            raise HTTPException(404, "Search scope not found") from exc
        except ExactSearchChanged:
            action_error, status = "Your sources changed. Search again to refresh these results.", 409
        except ExactSearchUnavailable:
            action_error, status = "We couldn't finish this search. Choose a smaller collection or saved set, then try again. If it keeps happening, check source preparation.", 503
        except ValueError as exc:
            action_error, status = str(exc), 400
        links = {}
        if results:
            for label, number in (("current", results.page), ("previous", results.page - 1), ("next", results.page + 1)):
                if 1 <= number <= results.pages:
                    links[label] = _query_url(f"/matters/{slug}/exact-search", q=q if using_expression else "",
                        words=words, phrase=phrase, exclude=exclude,
                        proximity_first=proximity_first, proximity_second=proximity_second,
                        proximity_gap=proximity_gap, proximity_order=proximity_order,
                        source_set=source_set, collection=collection, page=number,
                        case_sensitive="1" if case_sensitive else "", page_size=page_size, fingerprint=results.fingerprint)
        audit(request, "search.exact", "failure" if action_error else "success",
              context=auth_context(request), matter=matter,
              details={"result_count": results.total} if results else {})
        return templates.TemplateResponse(request=request, name="workbench_exact_search.html",
            status_code=status, context={
                **base_context(request, matter), "matter": matter, "query": q if using_expression else words,
                "words": words, "phrase": phrase, "exclude": exclude,
                "proximity_first": proximity_first, "proximity_second": proximity_second,
                "proximity_gap": proximity_gap, "proximity_order": proximity_order,
                "show_assistant_dock": False, "case_sensitive": case_sensitive,
                "clear_refinements_url": _query_url(f"/matters/{slug}/exact-search", words=words,
                    q=q if using_expression else ""),
                "source_sets": bench.workspace.source_sets(matter.matter_id),
                "collections": bench.workspace.source_collections(matter.matter_id),
                "source_set": source_set, "collection": collection,
                "selected_source_set": source_set, "selected_collection": collection,
                "results": results, "links": links, "error": action_error,
                "extraction_coverage_notice": str(_source_coverage(
                    bench.workspace.matter_readiness(matter.matter_id))["notice"]),
                "previews": {item.document_id: item.previews for item in results.items} if results else {},
            })

    from .workbench_search import register_evidence_search_route
    register_evidence_search_route(
        app, bench=bench, auth_context=auth_context, authorized_matter=authorized_matter,
        matter_readiness_projection=matter_readiness_projection, audit=audit,
    )

    @app.get("/matters/{slug}", response_class=HTMLResponse)
    def workspace(
        request: Request,
        slug: str,
        q: str = Query("", max_length=MAX_SEARCH_CHARS),
        mode: str = Query("ask", pattern="^(ask|search|sources)$"),
        support: str = Query("", max_length=64),
        play: bool = Query(False),
        conversation: str = Query("", max_length=80),
        source_set: str = Query("", max_length=80),
        notice: str = Query("", max_length=240),
        error: str = Query("", max_length=240),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            readiness = matter_readiness_projection(matter)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            active_conversation = bench.workspace.get_conversation(
                matter.matter_id, conversation or None
            )
            conversation_summaries = bench.workspace.conversation_summaries(
                matter.matter_id
            )
            active_conversation_summary = next(
                item
                for item in conversation_summaries
                if item.conversation_id == active_conversation.conversation_id
            )
            source_sets = bench.workspace.source_sets(matter.matter_id)
            reports = bench.workspace.reports(
                matter.matter_id,
                matter.owner_id if administrator_override else context.principal_id,
            )
            conversation_research = next(
                (
                    item
                    for item in bench.workspace.research_jobs(
                        matter.matter_id,
                        matter.owner_id
                        if administrator_override
                        else context.principal_id,
                    )
                    if item.conversation_id
                    == active_conversation.conversation_id
                    and item.state in {"queued", "running"}
                ),
                None,
            )
            selected_source_set_id = ""
            if source_set:
                selected_source_set_id = bench.workspace.source_set(
                    matter.matter_id, source_set
                ).source_set_id
        except KeyError as exc:
            raise HTTPException(404, "Matter, conversation, or source set not found") from exc
        if not administrator_override:
            bench.workspace.record_matter_activity(
                matter.matter_id,
                context.principal_id,
                "conversation",
                active_conversation.conversation_id,
            )
        action_error = error
        search_results: tuple[WorkbenchCitation, ...] = ()
        from .workbench_search import run_workspace_search_step
        mode, action_error, evidence_search_result, search_audit_kind, search_audit_details = run_workspace_search_step(
            request=request, bench=bench, matter=matter, q=q, mode=mode, action_error=action_error,
            readiness=readiness, selected_source_set_id=selected_source_set_id,
            conversation_id=active_conversation.conversation_id, retrieval_unavailable_exc=RetrievalUnavailable,
        )
        if search_audit_kind == "not_ready":
            audit(request, "search.execute", "failure", context=context, matter=matter, details=search_audit_details)
        elif search_audit_kind == "success":
            audit(request, "search.execute", "success", context=context, matter=matter, details=search_audit_details)
        elif search_audit_kind == "error":
            audit(request, "search.execute", "failure", context=context, matter=matter)
        support_view = None
        if support:
            try:
                support_view = bench.support(
                    matter,
                    support,
                    conversation_id=active_conversation.conversation_id,
                    autoplay=play,
                )
                audit(
                    request,
                    "support.open",
                    "success",
                    context=context,
                    matter=matter,
                )
            except KeyError as exc:
                raise HTTPException(404, "Source support is unavailable") from exc
        audit(
            request,
            "matter.open",
            "success",
            context=context,
            matter=matter,
            object_type="matter",
            object_id=matter.matter_id,
        )
        source_overview = bench.source_library(matter, view="overview")
        media_activity = media_activity_projection(matter)
        from .matter_context import MatterContextService
        saved_context, _ = MatterContextService(bench.assertion_service(matter)).inspect(
            matter.matter_id, matter.owner_id if administrator_override else context.principal_id)
        notebook_context_page = bench.workspace.notebook_page(
            matter.matter_id,
            matter.owner_id if administrator_override else context.principal_id,
            status="all",
            page_size=50,
        )
        from .workbench_assistant import saved_proposal_states
        from .workbench_proof import project_proof_messages
        with bench.workspace._lock:
            raw_messages = bench.workspace.messages(
                matter.matter_id, active_conversation.conversation_id
            )
            active_answer = (
                None
                if administrator_override
                else bench.workspace.latest_answer_job(
                    matter.matter_id,
                    active_conversation.conversation_id,
                    context.principal_id,
                )
            )
        workspace_messages = project_proof_messages(
            bench, matter, context.principal_id, raw_messages
        )
        return templates.TemplateResponse(
            request=request,
            name="workbench_workspace.html",
            context={
                **base_context(request, matter, readiness=readiness),
                "matter": matter,
                "review_mode": "quick",
                "sources": source_overview.items[:4],
                "source_total": source_overview.stats["total"],
                "searchable_source_count": int(readiness["searchable_count"]),
                "readiness": readiness,
                "media_activity": media_activity,
                "source_sets": source_sets,
                "reports": reports,
                "selected_source_set_id": selected_source_set_id,
                "conversations": conversation_summaries,
                "pinned_conversations": tuple(
                    item
                    for item in conversation_summaries
                    if item.state == "active" and item.is_pinned
                ),
                "recent_conversations": tuple(
                    item
                    for item in conversation_summaries
                    if item.state == "active" and not item.is_pinned
                ),
                "archived_conversations": tuple(
                    item for item in conversation_summaries if item.state == "archived"
                ),
                "conversation": active_conversation,
                "conversation_summary": active_conversation_summary,
                "messages": workspace_messages,
                "proposal_states": saved_proposal_states(
                    bench, matter.matter_id, context.principal_id, workspace_messages
                ),
                "active_answer": (
                    answer_projection(request, matter, active_answer)
                    if active_answer is not None
                    else None
                ),
                "active_research": conversation_research,
                "answer_request_key": f"answer-request-{uuid.uuid4().hex}",
                "query": q,
                "mode": mode,
                "search_results": search_results,
                "evidence_search": evidence_search_result,
                "support": support_view,
                "saved_context": saved_context,
                "notebook_context_items": tuple(
                    item
                    for item in notebook_context_page.items
                    if item.status != "dismissed"
                ),
                "confirmed_notebook_count": notebook_context_page.counts["confirmed"],
                "notice": notice,
                "error": action_error,
            },
        )

    @app.get("/matters/{slug}/media-activity")
    def matter_media_activity(request: Request, slug: str):
        try:
            matter = authorized_matter(request, slug)
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        return JSONResponse(
            media_activity_projection(matter),
            headers={"Cache-Control": "no-store"},
        )

"""Analysis routes for the local review workspace."""
from __future__ import annotations

from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from .compat_env import kerberos_headers
from .identity import SESSION_COOKIE
from .store_records import SharedEditConflict
from .store import NOTEBOOK_STATUSES, NOTEBOOK_TYPES
from .store_records import WorkspaceProblem


def install_analysis_routes(
    app, *, _query_url, audit, auth_context, authorized_matter, base_context, bench, identity,
    require_csrf, templates,
):
    @app.get("/matters/{slug}/notebook", response_class=HTMLResponse)
    def matter_notebook(
        request: Request,
        slug: str,
        q: str = Query("", max_length=200),
        item_type: str = Query("", alias="type", max_length=24),
        status: str = Query("", max_length=24),
        page: int = Query(1, ge=1, le=100_000),
        entity_page: int = Query(1, ge=1, le=100_000),
        assertion_page: int = Query(1, ge=1, le=100_000),
        edit: str = Query("", max_length=80),
        notice: str = Query("", max_length=240),
        error: str = Query("", max_length=240),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            read_actor_id = (
                matter.owner_id if administrator_override else context.principal_id
            )
            from .matter_knowledge import MatterKnowledgeService
            knowledge_service = MatterKnowledgeService(bench.assertion_service(matter))
            knowledge = knowledge_service.page(
                matter.matter_id, read_actor_id,
                entity_page=entity_page, assertion_page=assertion_page,
            )
            from .matter_context import MatterContextService
            context_selection, _ = MatterContextService(knowledge_service.assertions).inspect(
                matter.matter_id, read_actor_id)
            notebook_page = bench.workspace.notebook_page(
                matter.matter_id,
                read_actor_id,
                query=q,
                item_type=item_type,
                status=status,
                page=page,
            )
            references = {
                item.item_id: bench.workspace.notebook_references(
                    matter.matter_id, read_actor_id, item.item_id
                )
                for item in notebook_page.items
            }
            available_support_tokens = bench.available_notebook_support_tokens(
                matter,
                tuple(
                    reference
                    for item_references in references.values()
                    for reference in item_references
                ),
            )
            edit_item = (
                bench.workspace.notebook_item(
                    matter.matter_id, read_actor_id, edit
                )
                if edit
                else None
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter notebook item not found") from exc
        except WorkspaceProblem as exc:
            return PlainTextResponse(str(exc), status_code=400)
        if not administrator_override:
            bench.workspace.record_matter_activity(
                matter.matter_id,
                context.principal_id,
                "notebook",
                "notebook",
            )
        audit(
            request,
            "notebook.open",
            "success",
            context=context,
            matter=matter,
            object_type="notebook",
            object_id=matter.matter_id,
            details={"result_count": notebook_page.total},
        )
        def knowledge_url(*, notes=notebook_page.page,
                          identities=knowledge['entities']['page'],
                          assertions=knowledge['assertions']['page'],
                          note_status=notebook_page.status):
            return _query_url(
                f"/matters/{slug}/notebook",
                q=notebook_page.query,
                type=notebook_page.item_type,
                status=note_status,
                page=str(notes) if notes > 1 else "",
                entity_page=str(identities) if identities > 1 else "",
                assertion_page=str(assertions) if assertions > 1 else "",
            )

        current_knowledge_url = knowledge_url()

        def knowledge_record_url(kind, identifier=''):
            path = f'/matters/{slug}/{kind}' + ('/' + identifier if identifier else '')
            return _query_url(path, return_to=current_knowledge_url)

        def knowledge_source_url(token):
            return _query_url(f'/matters/{slug}', support=token,
                              entity_return_to=current_knowledge_url) + '#support-pane'

        response = templates.TemplateResponse(
            request=request,
            name="workbench_notebook.html",
            context={
                **base_context(request, matter),
                "matter": matter,
                "notebook": notebook_page,
                "references": references,
                "available_support_tokens": available_support_tokens,
                "edit_item": edit_item,
                "notebook_types": NOTEBOOK_TYPES,
                "notebook_statuses": NOTEBOOK_STATUSES,
                "source_sets": bench.workspace.source_sets(matter.matter_id),
                "notebook_url": lambda target_page: knowledge_url(notes=target_page),
                "notebook_status_url": lambda value: knowledge_url(notes=1, note_status=value),
                "knowledge": knowledge,
                "context_selection": context_selection,
                "knowledge_url": knowledge_url,
                "knowledge_record_url": knowledge_record_url,
                "knowledge_source_url": knowledge_source_url,
                "notice": notice,
                "error": error,
            },
            headers={"Cache-Control": "no-store"},
        )
        # Rendering and source validation may outlive the original access check.
        # Refresh session and provider authority without repeating the access audit.
        try:
            current = identity.resolve(request.cookies.get(SESSION_COOKIE))
            if current is not None and identity.auth_mode == "kerberos":
                current = identity.bind_kerberos_request(
                    current,
                    *kerberos_headers(request.headers),
                )
            if (
                current is None
                or current.principal_id != context.principal_id
                or not current.principal.active
                or (administrator_override and not current.is_administrator)
            ):
                raise KeyError(context.principal_id)
            bench.matter(slug, current.principal_id, administrator=administrator_override)
            with knowledge_service.assertions.repository.transaction(matter.matter_id, read_actor_id):
                pass
        except KeyError as exc:
            audit(request, "matter.access", "denied", context=context)
            raise HTTPException(404, "Matter is no longer available") from exc
        return response

    @app.get("/matters/{slug}/analysis", response_class=HTMLResponse)
    def matter_analysis(
        request: Request,
        slug: str,
        notice: str = Query("", max_length=240),
        error: str = Query("", max_length=240),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            read_actor_id = (
                matter.owner_id if administrator_override else context.principal_id
            )
            notebook_items = bench.workspace.all_notebook_items(
                matter.matter_id,
                read_actor_id,
                include_dismissed=False,
                limit=2_000,
            )
            timeline = tuple(
                sorted(
                    (
                        item
                        for item in notebook_items
                        if item.item_type in {"date", "event"}
                    ),
                    key=lambda item: (
                        (item.date_label or item.title).casefold(),
                        item.item_id,
                    ),
                )
            )
            entities = tuple(
                item
                for item in notebook_items
                if item.item_type in {"person", "place"}
            )
            notebook_references = {
                item.item_id: bench.workspace.notebook_references(
                    matter.matter_id, read_actor_id, item.item_id
                )
                for item in (*timeline, *entities)
            }
            findings = bench.workspace.review_findings(matter.matter_id)
            finding_references = {
                finding.finding_id: bench.workspace.review_finding_references(
                    matter.matter_id, finding.finding_id
                )
                for finding in findings
            }
            all_references = tuple(
                reference
                for references in (
                    *notebook_references.values(),
                    *finding_references.values(),
                )
                for reference in references
            )
            available_support_tokens = bench.available_notebook_support_tokens(
                matter, all_references
            )
            latest_run = bench.workspace.latest_analysis_run(matter.matter_id)
            source_overview = bench.source_library(matter, view="overview")
        except KeyError as exc:
            raise HTTPException(404, "Matter review map not found") from exc
        if not administrator_override:
            bench.workspace.record_matter_activity(
                matter.matter_id,
                context.principal_id,
                "analysis",
                "review-map",
            )
        audit(
            request,
            "analysis.open",
            "success",
            context=context,
            matter=matter,
            object_type="analysis",
            object_id=matter.matter_id,
            details={"count": len(findings)},
        )
        return templates.TemplateResponse(
            request=request,
            name="workbench_analysis.html",
            context={
                **base_context(request, matter),
                "matter": matter,
                "latest_run": latest_run,
                "timeline": timeline,
                "entities": entities,
                "findings": findings,
                "notebook_references": notebook_references,
                "finding_references": finding_references,
                "available_support_tokens": available_support_tokens,
                "source_stats": source_overview.stats,
                "notice": notice,
                "error": error,
            },
        )

    @app.post(
        "/matters/{slug}/analysis/refresh",
        dependencies=[Depends(require_csrf)],
    )
    def refresh_matter_analysis(request: Request, slug: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            bench.workspace.membership(matter.matter_id, context.principal_id)
            run = bench.run_review_analysis(matter, context.principal_id)
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/analysis", error=str(exc)),
                status_code=303,
            )
        except Exception:
            return RedirectResponse(
                _query_url(
                    f"/matters/{slug}/analysis",
                    error="The review map could not be refreshed. Existing review decisions are unchanged.",
                ),
                status_code=303,
            )
        audit(
            request,
            "analysis.refresh",
            "success",
            context=context,
            matter=matter,
            object_type="analysis",
            object_id=run.analysis_id,
            details={
                "count": run.finding_count,
                "source_count": run.source_count,
                "capped": bool(run.capped),
            },
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/analysis",
                notice=(
                    "Review map refreshed within bounded scan limits"
                    if run.capped
                    else "Review map refreshed"
                ),
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/analysis/findings/{finding_id}/status",
        dependencies=[Depends(require_csrf)],
    )
    def update_analysis_finding(
        request: Request,
        slug: str,
        finding_id: str,
        status: str = Form(..., max_length=24),
        expected_updated_at: str = Form(..., max_length=64),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            finding = bench.workspace.update_review_finding_status(
                matter.matter_id,
                finding_id,
                status,
                context.principal_id,
                expected_updated_at=expected_updated_at,
            )
        except SharedEditConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, "Review finding not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/analysis", error=str(exc)),
                status_code=303,
            )
        audit(
            request,
            "analysis.finding_status",
            "success",
            context=context,
            matter=matter,
            object_type="review_finding",
            object_id=finding.finding_id,
            details={"state": finding.status},
        )
        return RedirectResponse(
            _query_url(f"/matters/{slug}/analysis", notice="Review decision saved")
            + f"#{finding.finding_id}",
            status_code=303,
        )

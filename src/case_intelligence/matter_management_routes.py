"""Matter management routes for the local review workspace."""
from __future__ import annotations

import math
from urllib.parse import quote_plus, urlparse
from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from .identity import IdentityService
from .managed_storage import format_bytes
from .intake_receipts import IntakeReceipts
from .upload_contracts import MAX_UPLOAD_INTAKE_ITEMS, MAX_UPLOAD_SESSION_ITEMS, UploadProblem
from .source_locations import SourceLocationProblem
from .store_records import MatterRecord, MatterNameConflict, WorkspaceProblem


def install_matter_management_routes(
    app, *, MAX_UPLOAD_PREFLIGHT_REQUEST_BYTES, _query_url, activity_center_projection,
    assistant_context, audit, auth_context, authorized_matter, base_context, bench, identity,
    matter_readiness_projection, matter_resume_projection, media_activity_projection,
    require_csrf, require_matter_bundle_response_lease, source_catalog_projection, templates,
    transfer_matter_response_lease,
):
    @app.get("/", include_in_schema=False)
    def home(request: Request) -> RedirectResponse:
        context = auth_context(request)
        if context.is_administrator and not bench.matters(context.principal_id):
            return RedirectResponse("/admin/setup", status_code=303)
        matters = bench.matters(
            context.principal_id,
            administrator=context.is_administrator,
        )
        return RedirectResponse(
            f"/matters/{matters[0].slug}/home" if matters else "/matters/new",
            status_code=303,
        )

    @app.get("/activity", response_class=HTMLResponse, include_in_schema=False)
    def workspace_activity(
        request: Request,
        matter: str = Query("", max_length=80),
    ):
        context = auth_context(request)
        activity = activity_center_projection(context, active_slug=matter)
        return templates.TemplateResponse(
            request=request,
            name="workbench_activity_center.html",
            context={"activity": activity},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/matters/new", response_class=HTMLResponse)
    def new_matter(
        request: Request,
        error: str = Query("", max_length=240),
        notice: str = Query("", max_length=240),
    ):
        return templates.TemplateResponse(
            request=request,
            name="workbench_new_matter.html",
            context={**base_context(request), "error": error, "notice": notice},
        )

    @app.get("/matters/manage", response_class=HTMLResponse)
    def manage_matters(request: Request):
        from .case_lifecycle_notices import can_manage_closure
        context = auth_context(request)
        matters = bench.matters(
            context.principal_id,
            administrator=context.is_administrator,
        )
        rows: list[dict[str, object]] = []
        for matter in matters:
            try:
                membership = bench.workspace.membership(
                    matter.matter_id, context.principal_id
                )
            except KeyError:
                membership = None
            owner = bench.workspace.get_principal(matter.owner_id)
            is_owner = membership is not None and membership.role == "owner"
            if is_owner:
                authority_label = "You own this matter"
            elif context.is_administrator:
                authority_label = "Administrator oversight"
            else:
                authority_label = "Case team access"
            rows.append(
                {
                    "matter": matter,
                    "owner_name": owner.display_name,
                    "authority_label": authority_label,
                    "retention": bench.retention_projection(matter),
                    "can_close": is_owner or context.is_administrator,
                }
            )
        closure_recoveries: list[dict[str, object]] = []
        for matter in (
            *bench.workspace.closure_recovery_matters(context.principal_id,
                administrator_override=context.is_administrator),
            *bench.workspace.case_lifecycle.closing_matters(context.principal_id,
                administrator_override=context.is_administrator),
        ):
            owner = bench.workspace.get_principal(matter.owner_id)
            can_close = can_manage_closure(bench.workspace, matter.matter_id, context)
            closure_recoveries.append(
                {
                    "matter": matter,
                    "owner_name": owner.display_name,
                    "state": bench.workspace.matter_lifecycle(matter.matter_id).state,
                    "can_close": can_close,
                    "authority_label": ("Administrator oversight" if context.is_administrator
                        and matter.owner_id != context.principal_id else "You own this matter"
                        if can_close and matter.owner_id == context.principal_id else "Case team access"),
                    "administrator_override": bool(
                        context.is_administrator
                        and matter.owner_id != context.principal_id
                    ),
                }
            )
        audit(
            request,
            "matter.manage",
            "success",
            context=context,
            details={"count": len(rows) + len(closure_recoveries)},
        )
        return templates.TemplateResponse(
            request=request,
            name="workbench_manage_matters.html",
            context={
                **base_context(request),
                "managed_matters": tuple(rows),
                "closure_recoveries": tuple(closure_recoveries),
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/matters", dependencies=[Depends(require_csrf)])
    def create_matter(
        request: Request,
        name: str = Form(..., max_length=140),
        descriptor: str = Form("", max_length=240),
        retention_days: int | None = Form(None),
    ):
        context = auth_context(request)
        if retention_days not in {None, 7, 30, 60, 90}:
            return RedirectResponse(
                "/matters/new?error="
                + quote_plus("Choose a supported initial check-in interval."),
                status_code=303,
            )
        try:
            matter = bench.create_matter(
                name,
                descriptor,
                context.principal_id,
                retention_days=retention_days,
            )
        except WorkspaceProblem as exc:
            return RedirectResponse(
                "/matters/new?error=" + quote_plus(str(exc)), status_code=303
            )
        audit(
            request,
            "matter.create",
            "success",
            context=context,
            matter=matter,
            object_type="matter",
            object_id=matter.matter_id,
            details={"role": "owner", "state": "active"},
        )
        return RedirectResponse(f"/matters/{matter.slug}/setup", status_code=303)

    @app.post(
        "/matters/{slug}/retention",
        dependencies=[Depends(require_csrf)],
        include_in_schema=False,
    )
    def set_matter_retention(
        request: Request,
        slug: str,
        expires_on: str = Form(..., max_length=10),
        next_path: str = Form("", alias="next", max_length=2_048),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            bench.retention_for_date(matter, context.principal_id, expires_on)
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        except WorkspaceProblem as exc:
            destination = IdentityService.safe_next(
                next_path, default=f"/matters/{slug}"
            )
            return RedirectResponse(
                _query_url(destination.split("?", 1)[0], error=str(exc)),
                status_code=303,
            )
        audit(
            request,
            "matter.retention",
            "success",
            context=context,
            matter=matter,
            object_type="matter",
            object_id=matter.matter_id,
            details={"state": "scheduled", "role": "owner"},
        )
        destination = IdentityService.safe_next(
            next_path, default=f"/matters/{slug}"
        )
        return RedirectResponse(destination, status_code=303)

    @app.get(
        "/matters/{slug}/assistant",
        response_class=HTMLResponse,
        include_in_schema=False,
    )
    def matter_assistant(request: Request, slug: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            membership = bench.workspace.membership(
                matter.matter_id, context.principal_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        assistant = assistant_context(
            request,
            matter,
            context,
            membership_present=membership is not None,
            readiness=matter_readiness_projection(matter),
        )
        if assistant is None:
            raise HTTPException(404, "Matter assistant is unavailable")
        return templates.TemplateResponse(
            request=request,
            name="workbench_assistant.html",
            context={
                "assistant": assistant,
                "matter": matter,
                "actor_initials": context.initials,
                "csrf_token": context.csrf_token,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/matters/{slug}/processing-status")
    def matter_processing_status(request: Request, slug: str):
        try:
            matter = authorized_matter(request, slug)
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        return JSONResponse(
            matter_readiness_projection(matter),
            headers={"Cache-Control": "no-store"},
        )

    def render_matter_settings(
        request: Request, slug: str, *, proposed_name: str | None = None,
        rename_error: str = "", notice: str = "", status_code: int = 200,
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug, allow_administrator_write=True)
        owner = bench.workspace.get_principal(matter.owner_id)
        administrator_override = bool(
            context.is_administrator and matter.owner_id != context.principal_id
        )
        audit(
            request,
            "matter.settings",
            "success",
            context=context,
            matter=matter,
            object_type="matter",
            object_id=matter.matter_id,
            details={
                "role": "administrator" if administrator_override else "owner"
                if matter.owner_id == context.principal_id
                else "member"
            },
        )
        return templates.TemplateResponse(
            request=request,
            name="workbench_matter_settings.html",
            context={
                **base_context(request, matter),
                "matter": matter,
                "owner_name": owner.display_name,
                "administrator_override": administrator_override,
                "proposed_name": matter.display_name if proposed_name is None else proposed_name,
                "rename_error": rename_error,
                "notice": notice,
            },
            status_code=status_code,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/matters/{slug}/settings", response_class=HTMLResponse)
    def matter_settings(request: Request, slug: str, renamed: bool = False):
        return render_matter_settings(request, slug, notice="Matter renamed." if renamed else "")

    @app.post("/matters/{slug}/rename", dependencies=[Depends(require_csrf)])
    def rename_matter(
        request: Request, slug: str, name: str = Form("", max_length=4096),
        expected_name: str = Form("", max_length=140),
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug, allow_administrator_write=True)
        if matter.owner_id != context.principal_id and not context.is_administrator:
            audit(request, "matter.rename", "denied", context=context, matter=matter)
            raise HTTPException(403, "Only the matter owner or an administrator can rename this matter.")
        try:
            bench.workspace.rename_matter(
                slug, context.principal_id, name, expected_name=expected_name,
                administrator_override=context.is_administrator,
                request_id=request.state.request_id,
                session_id=context.session.session_id if context.session else None,
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        except WorkspaceProblem as exc:
            return render_matter_settings(
                request, slug, proposed_name=name, rename_error=str(exc),
                status_code=409 if isinstance(exc, MatterNameConflict) else 400,
            )
        return RedirectResponse(f"/matters/{slug}/settings?renamed=true", status_code=303)

    @app.get("/matters/{slug}/home", response_class=HTMLResponse)
    def matter_home(
        request: Request,
        slug: str,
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
            queue = bench.source_library(
                matter,
                view="list",
                status="ready",
                review="unreviewed",
                sort="oldest",
                page_size=25,
            )
            attention = bench.workspace.source_catalog_page(
                matter.matter_id, tone="attention", actionable_only=True,
                sort="status", limit=3,
            )
            catalog = bench.workspace.source_catalog_page(
                matter.matter_id, limit=1
            )
            media_activity = media_activity_projection(matter)
            resumes = matter_resume_projection(matter, context)
            notebook = bench.workspace.notebook_page(
                matter.matter_id,
                context.principal_id,
                administrator_override=administrator_override,
                status="all",
                page_size=10,
            )
            reports = bench.workspace.reports(
                matter.matter_id,
                context.principal_id,
                administrator_override=administrator_override,
            )
            findings = bench.workspace.review_findings(matter.matter_id)
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc

        queue_items = tuple(
            source_catalog_projection(
                matter,
                bench.workspace.source_catalog_record(matter.matter_id, row.document_id),
            )
            for row in queue.items[:4]
        )
        attention_items = tuple(
            source_catalog_projection(
                matter,
                bench.workspace.source_catalog_record(matter.matter_id, row.document_id),
            )
            for row in attention.items[:3]
        )
        continue_item = resumes[0] if resumes else (
            queue_items[0] if queue_items else None
        )
        continue_url = (
            str(continue_item["href"])
            if continue_item is not None
            else f"/matters/{matter.slug}"
        )
        stats = dict(catalog.stats)
        total = stats["total"]
        reviewed = stats["reviewed"]
        progress_percent = round((reviewed / total) * 100) if total else 0
        stats["attention"] = max(0, stats["attention"] - int(readiness["playback_only_count"]))
        status_parts = [
            f"{stats['ready']} searchable",
            f"{readiness['playback_only_count']} playback only" if readiness["playback_only_count"] else "",
            f"{stats['processing']} processing" if stats["processing"] else "",
            f"{stats['attention']} need attention" if stats["attention"] else "",
        ]
        audit(
            request,
            "matter.home",
            "success",
            context=context,
            matter=matter,
            object_type="matter",
            object_id=matter.matter_id,
            details={"count": total},
        )
        return templates.TemplateResponse(
            request=request,
            name="workbench_matter_home.html",
            context={
                **base_context(request, matter, readiness=readiness),
                "show_assistant_dock": False,
                "matter": matter,
                "continue_item": continue_item,
                "continue_url": continue_url,
                "recent_work": resumes[:3],
                "queue_items": queue_items,
                "queue_total": queue.total,
                "attention_items": attention_items,
                "stats": stats,
                "progress_percent": progress_percent,
                "status_line": " · ".join(part for part in status_parts if part),
                "media_activity": media_activity,
                "upload_limits": {
                    "direct": 10,
                    "items": MAX_UPLOAD_INTAKE_ITEMS,
                    "item_label": f"{MAX_UPLOAD_INTAKE_ITEMS:,}",
                    "batch_items": MAX_UPLOAD_SESSION_ITEMS,
                    "batch_item_label": f"{MAX_UPLOAD_SESSION_ITEMS:,}",
                    "preflight_request_bytes": MAX_UPLOAD_PREFLIGHT_REQUEST_BYTES,
                    "document_bytes": bench.storage_policy.document_file_bytes,
                    "media_bytes": bench.storage_policy.media_file_bytes,
                    "collection_bytes": bench.storage_policy.upload_session_bytes,
                    "document_label": format_bytes(
                        bench.storage_policy.document_file_bytes
                    ),
                    "media_label": format_bytes(bench.storage_policy.media_file_bytes),
                    "collection_label": format_bytes(
                        bench.storage_policy.upload_session_bytes
                    ),
                },
                "malware_scan_mode": bench.malware_scan_mode,
                "work_product_counts": {
                    "notes": notebook.total,
                    "findings": len(findings),
                    "reports": len(reports),
                },
                "notice": notice,
                "error": error,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/matters/{slug}/work-product", response_class=HTMLResponse)
    def matter_work_product(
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
            notebook = bench.workspace.notebook_page(
                matter.matter_id, read_actor_id, status="all", page_size=10
            )
            findings = bench.workspace.review_findings(matter.matter_id)
            reports = bench.workspace.reports(matter.matter_id, read_actor_id)
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        audit(
            request,
            "work_product.open",
            "success",
            context=context,
            matter=matter,
            details={"count": notebook.total + len(findings) + len(reports)},
        )
        return templates.TemplateResponse(
            request=request,
            name="workbench_work_product.html",
            context={
                **base_context(request, matter),
                "matter": matter,
                "notebook": notebook,
                "findings": findings,
                "reports": reports,
                "notice": notice,
                "error": error,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/matters/{slug}/setup", response_class=HTMLResponse)
    def setup_matter(
        request: Request,
        slug: str,
        plan: str = Query("", max_length=64),
        view: str = Query("overview", max_length=16),
        q: str = Query("", max_length=240),
        status: str = Query("", max_length=20),
        kind: str = Query("", max_length=12),
        review: str = Query("", max_length=20),
        collection: str = Query("", max_length=80),
        source_set: str = Query("", max_length=80),
        folder: str = Query("", max_length=2048),
        same_content: str = Query("", max_length=32),
        matching_only: bool = Query(False),
        folder_page: int = Query(1, ge=1, le=100_000),
        sort: str = Query("newest", max_length=20),
        page: int = Query(1, ge=1, le=100_000),
        page_size: int = Query(50, ge=1, le=100),
        receipt_page: int = Query(1, ge=1, le=100_000),
        notice: str = Query("", max_length=240),
        error: str = Query("", max_length=240),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            ingest_plan = (
                bench.workspace.get_ingest_plan(matter.matter_id, plan) if plan else None
            )
            plan_items = (
                bench.workspace.ingest_plan_items(matter.matter_id, plan)
                if ingest_plan is not None
                else ()
            )
            library = bench.source_library(
                matter,
                view=view,
                query=q,
                status=status,
                kind=kind,
                review=review,
                collection_id=collection,
                source_set_id=source_set,
                folder=folder,
                same_content=same_content, matching_only=matching_only,
                sort=sort,
                page=page,
                page_size=page_size,
            )
            folder_filters = dict(folder=library.folder, query_key=library.query.casefold(),
                tone=library.status, kind=library.kind, review_state=library.review,
                collection_id=library.collection_id, source_set_id=library.source_set_id,
                same_content=library.same_content, matching_only=library.matching_only)
            folders = bench.workspace.source_catalog_folders(matter.matter_id,
                **folder_filters, limit=50, offset=(folder_page - 1) * 50)
            folder_pages = max(math.ceil(folders.total / 50), 1)
            if folder_page > folder_pages:
                folder_page = folder_pages
                folders = bench.workspace.source_catalog_folders(matter.matter_id,
                    **folder_filters, limit=50, offset=(folder_page - 1) * 50)
            collections = bench.workspace.source_collections(matter.matter_id)
            source_sets = bench.workspace.source_sets(matter.matter_id)
            active_collection = next(
                (
                    item
                    for item in collections
                    if item.collection_id == library.collection_id
                ),
                None,
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter, import plan, or source group not found") from exc
        except WorkspaceProblem as exc:
            raise HTTPException(400, str(exc)) from exc

        def library_url(target_page: int, **changes: str) -> str:
            values = {
                "view": library.view,
                "q": library.query,
                "status": library.status,
                "kind": library.kind,
                "review": library.review,
                "collection": library.collection_id,
                "source_set": library.source_set_id,
                "folder": library.folder,
                "same_content": library.same_content,
                "matching_only": "true" if library.matching_only else "",
                "sort": library.sort,
                "page_size": str(library.page_size),
                "page": str(target_page),
            }
            values.update(changes)
            return _query_url(f"/matters/{matter.slug}/setup", **values)

        with bench.workspace._lock:
            team_members = bench.workspace.members(matter.matter_id)
            team_reasons = {
                member.principal_id: bench.workspace.access_reasons(matter.matter_id, member.principal_id)
                for member in team_members
            }
            matter_groups = bench.workspace.matter_group_grants(matter.matter_id)
            available_groups = bench.workspace.team_groups()
            inactive_direct_grants = tuple(
                member for member in bench.workspace.direct_members(matter.matter_id)
                if member.principal_id not in team_reasons
            )
        direct_principals = {
            principal_id for principal_id, reasons in team_reasons.items()
            if "Owner" in reasons or "Direct member" in reasons
        }
        return templates.TemplateResponse(
            request=request,
            name="workbench_setup.html",
            context={
                **base_context(request, matter),
                "matter": matter,
                "sources": library.items,
                "source_library": library,
                "source_collections": collections,
                "active_source_collection": active_collection,
                "source_sets": source_sets,
                "matter_storage": bench.matter_storage_projection(matter),
                "storage_policy": bench.storage_policy,
                "malware_scan_mode": bench.malware_scan_mode,
                "upload_limits": {
                    "direct": 10,
                    "items": MAX_UPLOAD_INTAKE_ITEMS,
                    "item_label": f"{MAX_UPLOAD_INTAKE_ITEMS:,}",
                    "batch_items": MAX_UPLOAD_SESSION_ITEMS,
                    "batch_item_label": f"{MAX_UPLOAD_SESSION_ITEMS:,}",
                    "preflight_request_bytes": MAX_UPLOAD_PREFLIGHT_REQUEST_BYTES,
                    "document_bytes": bench.storage_policy.document_file_bytes,
                    "media_bytes": bench.storage_policy.media_file_bytes,
                    "collection_bytes": bench.storage_policy.upload_session_bytes,
                    "document_label": format_bytes(
                        bench.storage_policy.document_file_bytes
                    ),
                    "media_label": format_bytes(bench.storage_policy.media_file_bytes),
                    "collection_label": format_bytes(
                        bench.storage_policy.upload_session_bytes
                    ),
                },
                "library_url": library_url,
                "source_return_query": urlparse(library_url(library.page, view="list", folder_page=str(folder_page))).query,
                "source_folders": folders,
                "folder_page": folder_page,
                "folder_pages": folder_pages,
                "folder_parent": library.folder.rpartition("/")[0],
                "recent_upload_sessions": bench.workspace.recent_upload_sessions(
                    matter.matter_id, context.principal_id
                ),
                "intake_receipts": IntakeReceipts(bench.workspace).recent(
                    matter.matter_id,
                    context.principal_id,
                    limit=11,
                    offset=(receipt_page - 1) * 10,
                    administrator_override=(
                        getattr(request.state, "administrator_matter_override", None)
                        == matter.matter_id
                    ),
                ),
                "receipt_page": receipt_page,
                "registered_locations": bench.source_registry.staff_locations(),
                "ingest_plan": ingest_plan,
                "plan_items": plan_items[:200],
                "plan_items_omitted": max(len(plan_items) - 200, 0),
                "notice": notice,
                "error": error,
                "members": team_members,
                "access_reasons": team_reasons,
                "inactive_direct_grants": inactive_direct_grants,
                "matter_groups": matter_groups,
                "available_groups": available_groups,
                "available_principals": tuple(
                    principal
                    for principal in identity.membership_candidates()
                    if principal.principal_id
                    not in direct_principals
                ),
            },
        )

    def reconcile_upload_session(
        matter: MatterRecord, actor_id: str, session_id: str
    ):
        session, items = bench.workspace.upload_session(
            matter.matter_id, actor_id, session_id
        )
        store = bench.source_store(matter)
        # Serialize staging inspection with this matter's chunk writes. Never
        # hold the process-wide workspace lock while touching the filesystem.
        with store._lock:
            session, items = bench.workspace.upload_session(
                matter.matter_id, actor_id, session_id
            )
            for item in items:
                if item.state not in {"pending", "uploading", "uploaded"}:
                    continue
                problem: str | None = None
                try:
                    actual = store.resumable_size(
                        item.upload_item_id, expected_size=item.expected_size
                    )
                except UploadProblem as exc:
                    problem = str(exc)
                if problem is None and actual == item.received_size:
                    continue
                # Terminal ledger transitions can commit during inspection.
                # Refresh only items needing recovery, and keep that read and
                # mutation atomic; ordinary scans need no per-item ledger query.
                with bench.workspace._lock:
                    item = bench.workspace.upload_item(
                        matter.matter_id, actor_id, session_id, item.upload_item_id
                    )
                    if item.state not in {"pending", "uploading", "uploaded"}:
                        continue
                    if problem is not None or actual < item.received_size:
                        bench.workspace.fail_upload_item(
                            matter.matter_id, actor_id, session_id,
                            item.upload_item_id,
                            problem if problem is not None else
                            "The saved upload is incomplete. Select this source in a new upload collection.",
                        )
                    elif actual > item.received_size:
                        try:
                            bench.workspace.set_upload_item_offset(
                                matter.matter_id, actor_id, session_id,
                                item.upload_item_id, item.received_size, actual,
                            )
                        except WorkspaceProblem:
                            current = bench.workspace.upload_item(
                                matter.matter_id, actor_id, session_id, item.upload_item_id
                            )
                            if (current.received_size, current.state) == (
                                item.received_size, item.state
                            ):
                                raise
                            # Another writer won the compare-and-set. Do not
                            # retry stale bytes against a newer ledger state.
            return bench.workspace.upload_session(matter.matter_id, actor_id, session_id)

    from .case_lifecycle_routes import register_case_lifecycle_routes
    register_case_lifecycle_routes(
        app, bench=bench, identity=identity, templates=templates, auth_context=auth_context,
        base_context=base_context, require_csrf=require_csrf,
        require_response_lease=require_matter_bundle_response_lease,
        transfer_response_lease=transfer_matter_response_lease,
    )

    @app.post(
        "/matters/{slug}/members",
        dependencies=[Depends(require_csrf)],
    )
    def add_matter_member(
        request: Request,
        slug: str,
        principal_id: str = Form(..., max_length=100),
    ):
        matter = authorized_matter(
            request,
            slug,
            allow_administrator_write=True,
        )
        context = auth_context(request)
        allowed = {
            principal.principal_id for principal in identity.membership_candidates()
        }
        if principal_id not in allowed:
            audit(
                request,
                "membership.add",
                "denied",
                context=context,
                matter=matter,
            )
            raise HTTPException(403, "That identity cannot be added.")
        try:
            membership = bench.workspace.add_member(
                matter.matter_id,
                principal_id,
                context.principal_id,
                administrator_override=context.is_administrator,
            )
        except WorkspaceProblem as exc:
            audit(
                request,
                "membership.add",
                "denied",
                context=context,
                matter=matter,
                object_type="principal",
                object_id=principal_id,
            )
            raise HTTPException(403, str(exc)) from exc
        audit(
            request,
            "membership.add",
            "success",
            context=context,
            matter=matter,
            object_type="principal",
            object_id=membership.principal_id,
            details={"role": membership.role},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/setup",
                notice=f"{membership.display_name} added to the case team",
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/members/{principal_id}/remove",
        dependencies=[Depends(require_csrf)],
    )
    def remove_matter_member(request: Request, slug: str, principal_id: str):
        matter = authorized_matter(
            request,
            slug,
            allow_administrator_write=True,
        )
        context = auth_context(request)
        try:
            target = bench.workspace.get_principal(principal_id)
            bench.workspace.revoke_member(
                matter.matter_id,
                principal_id,
                context.principal_id,
                administrator_override=context.is_administrator,
            )
        except KeyError as exc:
            raise HTTPException(404, "Case team member not found") from exc
        except WorkspaceProblem as exc:
            audit(
                request,
                "membership.revoke",
                "denied",
                context=context,
                matter=matter,
                object_type="principal",
                object_id=principal_id,
            )
            raise HTTPException(403, str(exc)) from exc
        audit(
            request,
            "membership.revoke",
            "success",
            context=context,
            matter=matter,
            object_type="principal",
            object_id=principal_id,
            details={"role": "member"},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/setup",
                notice=f"Direct grant removed for {target.display_name}; any group grants still apply",
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/registered-sources/preflight",
        dependencies=[Depends(require_csrf)],
    )
    def preflight_registered_sources(
        request: Request,
        slug: str,
        source_location_id: str = Form(..., max_length=64),
        relative_folder: str = Form("", max_length=2_048),
    ):
        try:
            matter = authorized_matter(request, slug)
            preflight = bench.source_registry.preflight(
                source_location_id, relative_folder
            )
            if not preflight.supported:
                raise SourceLocationProblem(
                    "No supported PDF, DOCX, or TXT sources were found in that folder."
                )
            plan = bench.workspace.create_ingest_plan(matter.matter_id, preflight)
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        except SourceLocationProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/setup", error=str(exc)), status_code=303
            )
        audit(
            request,
            "source.preflight",
            "success",
            matter=matter,
            object_type="ingest_plan",
            object_id=plan.plan_id,
            details={"count": plan.supported_count, "state": plan.state},
        )
        return RedirectResponse(
            _query_url(f"/matters/{slug}/setup", plan=plan.plan_id), status_code=303
        )

    @app.post(
        "/matters/{slug}/registered-sources/{plan_id}/confirm",
        dependencies=[Depends(require_csrf)],
    )
    def confirm_registered_sources(request: Request, slug: str, plan_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            plan = bench.workspace.get_ingest_plan(matter.matter_id, plan_id)
            items = bench.workspace.ingest_plan_items(matter.matter_id, plan_id)
        except KeyError as exc:
            raise HTTPException(404, "Matter or import plan not found") from exc
        if plan.state != "review":
            return PlainTextResponse("That import plan has already been resolved.", status_code=409)
        if bench.ingestion is None:
            return PlainTextResponse(
                "Background ingestion is not enabled for this workbench.", status_code=503
            )
        store = bench.source_store(matter)
        created: list[str] = []
        mapping: dict[int, str] = {}
        try:
            documents = store.register_linked_sources(
                source_location_id=plan.source_location_id,
                sources=items,
            )
            created.extend(document.document_id for document in documents)
            mapping.update(
                {item.ordinal: document.document_id for item, document in zip(items, documents, strict=True)}
            )
            bench.workspace.confirm_ingest_plan(
                matter.matter_id,
                plan_id,
                mapping,
                context.principal_id,
            )
        except UploadProblem as exc:
            for document_id in created:
                store.remove(document_id)
            return RedirectResponse(
                _query_url(f"/matters/{slug}/setup", error=str(exc)), status_code=303
            )
        except Exception:
            for document_id in created:
                store.remove(document_id)
            return PlainTextResponse(
                "The import plan could not be queued. No new sources were added.",
                status_code=503,
            )
        bench.ingestion.notify()
        audit(
            request,
            "source.import_confirm",
            "success",
            matter=matter,
            object_type="ingest_plan",
            object_id=plan_id,
            details={"count": len(created), "state": "queued"},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/setup",
                notice=f"{len(created)} registered source(s) queued",
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/registered-sources/{plan_id}/cancel",
        dependencies=[Depends(require_csrf)],
    )
    def cancel_registered_sources(request: Request, slug: str, plan_id: str):
        try:
            matter = authorized_matter(request, slug)
            bench.workspace.cancel_ingest_plan(matter.matter_id, plan_id)
        except KeyError as exc:
            raise HTTPException(404, "Matter or import plan not found") from exc
        audit(
            request,
            "source.import_cancel",
            "success",
            matter=matter,
            object_type="ingest_plan",
            object_id=plan_id,
            details={"state": "cancelled"},
        )
        return RedirectResponse(f"/matters/{slug}/setup", status_code=303)

    return (
        matter_home, reconcile_upload_session,
    )

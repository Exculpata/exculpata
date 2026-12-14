"""Report routes for the local review workspace."""
from __future__ import annotations

from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from .report_compilation import CompilationProblem
from .evidence_contracts import format_timestamp
from .upload_contracts import is_media_type
from .store_records import WorkspaceProblem, ReportEditConflict
from .export_contracts import ExportProblem


def install_report_routes(
    app, *, app_context, require_csrf, require_matter_response_lease,
):
    @app.get("/matters/{slug}/reports/new", response_class=HTMLResponse)
    def new_compiled_report(request: Request, slug: str,
                            selected_from: str = Query("", alias="from", max_length=160),
                            job: str = Query("", max_length=100),
                            error: str = Query("", max_length=240)):
        matter = app_context.authorized_matter(request, slug)
        if getattr(request.state, "administrator_matter_override", None) == matter.matter_id:
            raise HTTPException(403, "Report creation requires membership in this matter's review team.")
        actor = app_context.auth_context(request).principal_id
        try:
            active = app_context.bench.report_compilation.jobs.get(matter.matter_id, actor, job) if job else None
            if active and active.state == "succeeded" and active.report_id:
                return RedirectResponse(app_context.query_url(f"/matters/{slug}/reports", report=active.report_id, notice="Your draft is ready to read and refine."), status_code=303)
            return app_context.render_report_compilation(request, matter, job=active, selected_from=selected_from, error=error)
        except KeyError as exc:
            raise HTTPException(404, "Saved review work not found") from exc
        except WorkspaceProblem as exc:
            return app_context.render_report_compilation(request, matter, error=str(exc), status_code=409)

    @app.post("/matters/{slug}/reports/compile", dependencies=[Depends(require_csrf)])
    def compile_matter_report(request: Request, slug: str,
                              kind: str = Form(..., max_length=24), topic: str = Form("", max_length=500),
                              selection: list[str] = Form([]), request_key: str = Form(..., max_length=120)):
        matter = app_context.authorized_matter(request, slug)
        actor = app_context.auth_context(request).principal_id
        try:
            if not 1 <= len(selection) <= 20:
                raise CompilationProblem("Choose between 1 and 20 items of saved work for this draft.")
            job, created = app_context.bench.report_compilation.jobs.queue(matter.matter_id, actor, kind, topic, selection, request_key)
        except (WorkspaceProblem, CompilationProblem) as exc:
            return app_context.render_report_compilation(request, matter, kind=kind, topic=topic, selected=selection, error=str(exc), status_code=409)
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        app_context.bench.report_compilation.notify()
        app_context.audit(request, "report.compile", "success", context=app_context.auth_context(request), matter=matter,
              object_type="report_compilation", object_id=job.job_id, details={"state": job.state, "count": len(selection)})
        return RedirectResponse(app_context.query_url(f"/matters/{slug}/reports/new", job=job.job_id), status_code=303)

    @app.get("/matters/{slug}/reports/compile/{job_id}/status")
    def compiled_report_status(request: Request, slug: str, job_id: str):
        matter = app_context.authorized_matter(request, slug)
        try:
            job = app_context.bench.report_compilation.jobs.get(matter.matter_id, app_context.auth_context(request).principal_id, job_id)
        except KeyError as exc:
            raise HTTPException(404, "Report preparation not found") from exc
        target = app_context.query_url(f"/matters/{slug}/reports", report=job.report_id) if job.state == "succeeded" and job.report_id else app_context.query_url(f"/matters/{slug}/reports/new", job=job.job_id)
        message = "This draft was deleted. Retry to create another draft." if job.state == "succeeded" and not job.report_id else job.message
        return JSONResponse({"state": job.state, "message": message,
            "terminal": job.state in {"succeeded", "failed", "cancelled"}, "result_url": target}, headers={"Cache-Control": "no-store"})

    @app.post("/matters/{slug}/reports/compile/{job_id}/cancel", dependencies=[Depends(require_csrf)])
    def cancel_compiled_report(request: Request, slug: str, job_id: str):
        matter = app_context.authorized_matter(request, slug)
        try:
            job = app_context.bench.report_compilation.jobs.cancel(matter.matter_id, app_context.auth_context(request).principal_id, job_id)
        except KeyError as exc:
            raise HTTPException(404, "Report preparation not found") from exc
        app_context.audit(request, "report.cancel", "success", context=app_context.auth_context(request), matter=matter,
              object_type="report_compilation", object_id=job.job_id, details={"state": job.state})
        return RedirectResponse(app_context.query_url(f"/matters/{slug}/reports/new", job=job_id), status_code=303)

    @app.post("/matters/{slug}/reports/compile/{job_id}/retry", dependencies=[Depends(require_csrf)])
    def retry_compiled_report(request: Request, slug: str, job_id: str):
        matter = app_context.authorized_matter(request, slug)
        try:
            job = app_context.bench.report_compilation.jobs.retry(matter.matter_id, app_context.auth_context(request).principal_id, job_id)
        except KeyError as exc:
            raise HTTPException(404, "Report preparation not found") from exc
        except CompilationProblem as exc:
            return app_context.render_report_compilation(request, matter, error=str(exc), status_code=409)
        app_context.audit(request, "report.retry", "success", context=app_context.auth_context(request), matter=matter,
              object_type="report_compilation", object_id=job.job_id, details={"state": job.state})
        app_context.bench.report_compilation.notify()
        return RedirectResponse(app_context.query_url(f"/matters/{slug}/reports/new", job=job_id), status_code=303)

    @app.get("/matters/{slug}/reports", response_class=HTMLResponse)
    def matter_reports(
        request: Request,
        slug: str,
        report: str = Query("", max_length=80),
        edit: bool = Query(False),
        notice: str = Query("", max_length=240),
        error: str = Query("", max_length=240),
    ):
        context = app_context.auth_context(request)
        try:
            matter = app_context.authorized_matter(request, slug)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            read_actor_id = (
                matter.owner_id if administrator_override else context.principal_id
            )
            reports = app_context.bench.workspace.reports(matter.matter_id, read_actor_id)
            active_report = (
                app_context.bench.workspace.report(matter.matter_id, report)
                if report
                else (reports[0] if reports else None)
            )
            sections = (
                app_context.bench.workspace.report_sections(
                    matter.matter_id, active_report.report_id
                )
                if active_report is not None
                else ()
            )
            citations = {
                section.section_id: app_context.bench.workspace.report_citations(
                    matter.matter_id,
                    active_report.report_id,
                    section.section_id,
                )
                for section in sections
            }
            citation_hrefs = app_context.report_citation_hrefs(
                matter, (citation for values in citations.values() for citation in values)
            )
            store = app_context.bench.source_store(matter)
            notebook_items = app_context.bench.workspace.all_notebook_items(
                matter.matter_id,
                read_actor_id,
                include_dismissed=False,
                limit=250,
            )
            findings = tuple(
                item
                for item in app_context.bench.workspace.review_findings(matter.matter_id)
                if item.status != "dismissed"
            )
            clips: list[dict[str, object]] = []
            for document in store.documents.values():
                if not is_media_type(document.media_type):
                    continue
                for clip in app_context.bench.workspace.media_clips(
                    matter.matter_id, document.document_id, document.version_id
                ):
                    clips.append(
                        {
                            "clip": clip,
                            "source_name": document.display_name,
                            "location": (
                                f"{format_timestamp(clip.start_ms)}–"
                                f"{format_timestamp(clip.end_ms)}"
                            ),
                        }
                    )
            clips.sort(
                key=lambda item: (
                    str(item["source_name"]).casefold(),
                    item["clip"].start_ms,
                )
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter report not found") from exc
        if not administrator_override:
            app_context.bench.workspace.record_matter_activity(
                matter.matter_id,
                context.principal_id,
                "report",
                active_report.report_id if active_report is not None else "reports",
            )
        app_context.audit(
            request,
            "report.open",
            "success",
            context=context,
            matter=matter,
            object_type="report",
            object_id=active_report.report_id if active_report is not None else None,
            details={"count": len(reports)},
        )
        return app_context.templates.TemplateResponse(
            request=request,
            name="workbench_reports.html",
            context={
                **app_context.base_context(request, matter),
                "matter": matter,
                "reports": reports,
                "report": active_report,
                "sections": sections,
                "citations": citations,
                "citation_hrefs": citation_hrefs,
                "notebook_items": notebook_items,
                "findings": findings,
                "clips": tuple(clips[:250]),
                "notice": notice,
                "error": error,
                "report_edit": edit and not administrator_override,
                "report_can_write": not administrator_override,
                "show_assistant_dock": False,
                "report_labels": app_context.report_labels,
                "compilation_jobs": app_context.bench.report_compilation.jobs.list(matter.matter_id, context.principal_id, actionable_only=True) if not administrator_override else (),
            },
        )

    @app.post("/matters/{slug}/reports", dependencies=[Depends(require_csrf)])
    def create_matter_report(
        request: Request,
        slug: str,
        title: str = Form(..., max_length=200),
        purpose: str = Form("", max_length=2_000),
    ):
        context = app_context.auth_context(request)
        try:
            matter = app_context.authorized_matter(request, slug)
            created = app_context.bench.workspace.create_report(
                matter.matter_id, context.principal_id, title, purpose
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                app_context.query_url(f"/matters/{slug}/reports", error=str(exc)),
                status_code=303,
            )
        app_context.audit(
            request,
            "report.create",
            "success",
            context=context,
            matter=matter,
            object_type="report",
            object_id=created.report_id,
        )
        return RedirectResponse(
            app_context.query_url(
                f"/matters/{slug}/reports",
                report=created.report_id,
                notice="Report draft created",
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/reports/{report_id}",
        dependencies=[Depends(require_csrf)],
    )
    def update_matter_report(
        request: Request,
        slug: str,
        report_id: str,
        title: str = Form(..., max_length=200),
        purpose: str = Form("", max_length=2_000),
        status: str = Form("draft", max_length=16),
        expected_updated_at: str = Form("", max_length=64),
    ):
        context = app_context.auth_context(request)
        matter = app_context.authorized_matter(request, slug)
        draft = dict(title=title, purpose=purpose, status=status)
        try:
            updated = app_context.bench.workspace.update_report(
                matter.matter_id,
                report_id,
                context.principal_id,
                expected_updated_at=expected_updated_at,
                title=title,
                purpose=purpose,
                status=status,
            )
        except KeyError:
            return app_context.report_edit_recovery(request, slug, report_id, error="Report unavailable.", mode="header", draft=draft)
        except WorkspaceProblem as exc:
            return app_context.report_edit_recovery(request, slug, report_id, error=str(exc), mode="header", draft=draft,
                                        status_code=409 if isinstance(exc, ReportEditConflict) else 400)
        app_context.audit(
            request,
            "report.update",
            "success",
            context=context,
            matter=matter,
            object_type="report",
            object_id=updated.report_id,
            details={"state": updated.status},
        )
        return RedirectResponse(
            app_context.query_url(
                f"/matters/{slug}/reports",
                report=report_id,
                notice="Report details saved",
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/reports/{report_id}/sections",
        dependencies=[Depends(require_csrf)],
    )
    def add_manual_report_section(
        request: Request,
        slug: str,
        report_id: str,
        heading: str = Form(..., max_length=200),
        body: str = Form("", max_length=50_000),
        expected_status: str = Form("", max_length=16),
    ):
        context = app_context.auth_context(request)
        matter = app_context.authorized_matter(request, slug)
        draft = dict(heading=heading, body=body)
        try:
            section = app_context.bench.workspace.add_report_section(
                matter.matter_id,
                report_id,
                context.principal_id,
                expected_status=expected_status,
                heading=heading,
                body=body,
            )
        except KeyError:
            return app_context.report_edit_recovery(request, slug, report_id, error="Report unavailable.", mode="append", draft=draft)
        except WorkspaceProblem as exc:
            return app_context.report_edit_recovery(request, slug, report_id, error=str(exc), mode="append", draft=draft,
                                        status_code=409 if isinstance(exc, ReportEditConflict) else 400)
        app_context.audit(
            request,
            "report.section_add",
            "success",
            context=context,
            matter=matter,
            object_type="report_section",
            object_id=section.section_id,
        )
        return RedirectResponse(
            app_context.query_url(
                f"/matters/{slug}/reports",
                report=report_id,
                notice="Section added",
            )
            + f"#{section.section_id}",
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/reports/{report_id}/from-notebook/{item_id}",
        dependencies=[Depends(require_csrf)],
    )
    def add_notebook_report_material(
        request: Request, slug: str, report_id: str, item_id: str,
        expected_status: str = Form("", max_length=16),
    ):
        return app_context.add_report_material(request, slug, report_id, "notebook", item_id, expected_status)

    @app.post(
        "/matters/{slug}/reports/{report_id}/from-finding/{finding_id}",
        dependencies=[Depends(require_csrf)],
    )
    def add_finding_report_material(
        request: Request, slug: str, report_id: str, finding_id: str,
        expected_status: str = Form("", max_length=16),
    ):
        return app_context.add_report_material(request, slug, report_id, "finding", finding_id, expected_status)

    @app.post(
        "/matters/{slug}/reports/{report_id}/from-clip/{clip_id}",
        dependencies=[Depends(require_csrf)],
    )
    def add_clip_report_material(
        request: Request, slug: str, report_id: str, clip_id: str,
        expected_status: str = Form("", max_length=16),
    ):
        return app_context.add_report_material(request, slug, report_id, "media_clip", clip_id, expected_status)

    @app.post(
        "/matters/{slug}/reports/{report_id}/from-answer/{conversation_id}/{message_id}",
        dependencies=[Depends(require_csrf)],
    )
    def add_answer_report_material(
        request: Request,
        slug: str,
        report_id: str,
        conversation_id: str,
        message_id: str,
        expected_status: str = Form("", max_length=16),
    ):
        context = app_context.auth_context(request)
        try:
            matter = app_context.authorized_matter(request, slug)
            section = app_context.bench.add_answer_to_report(
                matter,
                context.principal_id,
                report_id,
                conversation_id,
                message_id,
                expected_status=expected_status,
            )
        except KeyError as exc:
            raise HTTPException(404, "Answer or report not found") from exc
        except WorkspaceProblem as exc:
            return app_context.report_edit_recovery(request, slug, report_id, error=str(exc),
                                        status_code=409 if isinstance(exc, ReportEditConflict) else 400)
        app_context.audit(
            request,
            "report.answer_add",
            "success",
            context=context,
            matter=matter,
            object_type="report_section",
            object_id=section.section_id,
        )
        return RedirectResponse(
            app_context.query_url(
                f"/matters/{slug}/reports",
                report=report_id,
                notice="Answer and its current citations added to report",
            )
            + f"#{section.section_id}",
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/reports/{report_id}/sections/{section_id}",
        dependencies=[Depends(require_csrf)],
    )
    def update_matter_report_section(
        request: Request,
        slug: str,
        report_id: str,
        section_id: str,
        heading: str = Form(..., max_length=200),
        body: str = Form("", max_length=50_000),
        expected_updated_at: str = Form("", max_length=64),
        expected_status: str = Form("", max_length=16),
    ):
        context = app_context.auth_context(request)
        matter = app_context.authorized_matter(request, slug)
        draft = dict(heading=heading, body=body)
        try:
            section = app_context.bench.workspace.update_report_section(
                matter.matter_id,
                report_id,
                section_id,
                context.principal_id,
                expected_updated_at=expected_updated_at,
                expected_status=expected_status,
                heading=heading,
                body=body,
            )
        except KeyError:
            return app_context.report_edit_recovery(request, slug, report_id, error="Report unavailable.", mode="section", draft=draft, section_id=section_id)
        except WorkspaceProblem as exc:
            return app_context.report_edit_recovery(request, slug, report_id, error=str(exc), mode="section", draft=draft, section_id=section_id,
                                        status_code=409 if isinstance(exc, ReportEditConflict) else 400)
        app_context.audit(
            request,
            "report.section_update",
            "success",
            context=context,
            matter=matter,
            object_type="report_section",
            object_id=section.section_id,
        )
        return RedirectResponse(
            app_context.query_url(
                f"/matters/{slug}/reports", report=report_id, notice="Section saved"
            )
            + f"#{section.section_id}",
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/reports/{report_id}/sections/{section_id}/move",
        dependencies=[Depends(require_csrf)],
    )
    def move_matter_report_section(
        request: Request,
        slug: str,
        report_id: str,
        section_id: str,
        direction: str = Form(..., max_length=8),
        expected_updated_at: str = Form("", max_length=64),
    ):
        context = app_context.auth_context(request)
        try:
            matter = app_context.authorized_matter(request, slug)
            app_context.bench.workspace.move_report_section(
                matter.matter_id,
                report_id,
                section_id,
                context.principal_id,
                direction,
                expected_updated_at=expected_updated_at,
            )
        except KeyError as exc:
            raise HTTPException(404, "Report section not found") from exc
        except WorkspaceProblem as exc:
            return app_context.report_edit_recovery(request, slug, report_id, error=str(exc),
                                        status_code=409 if isinstance(exc, ReportEditConflict) else 400)

        return RedirectResponse(
            app_context.query_url(f"/matters/{slug}/reports", report=report_id)
            + f"#{section_id}",
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/reports/{report_id}/sections/{section_id}/delete",
        dependencies=[Depends(require_csrf)],
    )
    def delete_matter_report_section(
        request: Request, slug: str, report_id: str, section_id: str,
        expected_updated_at: str = Form("", max_length=64),
        expected_status: str = Form("", max_length=16),
    ):
        context = app_context.auth_context(request)
        try:
            matter = app_context.authorized_matter(request, slug)
            app_context.bench.workspace.delete_report_section(
                matter.matter_id,
                report_id,
                section_id,
                context.principal_id,
                expected_updated_at=expected_updated_at,
                expected_status=expected_status,
            )
        except KeyError as exc:
            raise HTTPException(404, "Report section not found") from exc
        except WorkspaceProblem as exc:
            return app_context.report_edit_recovery(request, slug, report_id, error=str(exc))
        app_context.audit(
            request,
            "report.section_delete",
            "success",
            context=context,
            matter=matter,
            object_type="report_section",
            object_id=section_id,
            details={"state": "deleted"},
        )
        return RedirectResponse(
            app_context.query_url(
                f"/matters/{slug}/reports",
                report=report_id,
                notice="Section removed",
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/reports/{report_id}/delete",
        dependencies=[Depends(require_csrf)],
    )
    def delete_matter_report(
        request: Request, slug: str, report_id: str,
        expected_updated_at: str = Form("", max_length=64),
    ):
        context = app_context.auth_context(request)
        try:
            matter = app_context.authorized_matter(request, slug)
            deleted = app_context.bench.workspace.delete_report(
                matter.matter_id, report_id, context.principal_id, expected_updated_at=expected_updated_at
            )
        except KeyError as exc:
            raise HTTPException(404, "Report not found") from exc
        except WorkspaceProblem as exc:
            return app_context.report_edit_recovery(request, slug, report_id, error=str(exc))
        app_context.audit(
            request,
            "report.delete",
            "success",
            context=context,
            matter=matter,
            object_type="report",
            object_id=deleted.report_id,
            details={"state": "deleted"},
        )
        return RedirectResponse(
            app_context.query_url(f"/matters/{slug}/reports", notice="Report deleted"),
            status_code=303,
        )

    @app.get(
        "/matters/{slug}/reports/{report_id}/export",
        dependencies=[Depends(require_matter_response_lease)],
    )
    def export_matter_report(
        request: Request,
        slug: str,
        report_id: str,
        format_name: str = Query("docx", alias="format", pattern="^(docx|markdown)$"),
    ):
        context = app_context.auth_context(request)
        try:
            matter = app_context.response_lease_matter(request, slug)
            report = app_context.bench.workspace.report(matter.matter_id, report_id)
            sections = app_context.bench.workspace.report_sections(matter.matter_id, report_id)
            entries = tuple(
                (
                    section,
                    app_context.bench.workspace.report_citations(
                        matter.matter_id, report_id, section.section_id
                    ),
                )
                for section in sections
            )
            artifact = app_context.bench.export_report_work_product(
                matter, report, entries, format_name
            )
        except KeyError as exc:
            raise HTTPException(404, "Report not found") from exc
        except ExportProblem as exc:
            return PlainTextResponse(str(exc), status_code=400)
        app_context.audit(
            request,
            "report.export",
            "success",
            context=context,
            matter=matter,
            object_type="report",
            object_id=report.report_id,
            details={"format": format_name, "count": len(entries)},
        )
        return app_context.download_response(request, artifact)

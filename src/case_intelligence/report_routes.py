"""Report drafting, revision recovery and delivery on the shared matter authority."""
from __future__ import annotations

from typing import Literal

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from .media_evidence import format_timestamp
from .pilot_uploads import is_media_type
from .report_compilation import CompilationProblem
from .review_navigation import post_redirect, query_url
from .work_product_exports import ExportProblem
from .workspace_store import ReportEditConflict, WorkspaceProblem


def _edit_problem(app_context, request, slug, report_id, exc, **draft):
    missing = isinstance(exc, KeyError)
    return app_context.report_edit_recovery(
        request, slug, report_id, **draft,
        error="Report unavailable." if missing else str(exc),
        status_code=409 if missing or isinstance(exc, ReportEditConflict) else 400,
    )


def _section_saved(app_context, request, matter, section, action, notice, *, details=None):
    app_context.audit(
        request, action, "success", matter=matter, object_type="report_section",
        object_id=section.section_id, details=details,
    )
    return post_redirect(
        f"/matters/{matter.slug}/reports", report=section.report_id, notice=notice,
        fragment=f"#{section.section_id}",
    )


def _write_section(app_context, request, slug, report_id, draft, expected_status,
                   *, section_id="", expected_updated_at=""):
    matter = app_context.authorized_matter(request, slug)
    actor = app_context.auth_context(request).principal_id
    workspace = app_context.bench.workspace
    try:
        if section_id:
            section = workspace.update_report_section(
                matter.matter_id, report_id, section_id, actor, **draft,
                expected_updated_at=expected_updated_at, expected_status=expected_status,
            )
            action, notice = "report.section_update", "Section saved"
        else:
            section = workspace.add_report_section(
                matter.matter_id, report_id, actor, **draft, expected_status=expected_status,
            )
            action, notice = "report.section_add", "Section added"
    except (KeyError, WorkspaceProblem) as exc:
        return _edit_problem(
            app_context, request, slug, report_id, exc, mode="section" if section_id else "append",
            draft=draft, section_id=section_id,
        )
    return _section_saved(app_context, request, matter, section, action, notice)


def install_report_routes(app: FastAPI, app_context):
    csrf = [Depends(app_context.require_csrf)]

    @app.get("/matters/{slug}/reports/new", response_class=HTMLResponse)
    def new_compiled_report(
        request: Request, slug: str, selected_from: str = Query("", alias="from", max_length=160),
        job: str = Query("", max_length=100), error: str = Query("", max_length=240),
    ):
        matter = app_context.authorized_matter(request, slug)
        if getattr(request.state, "administrator_matter_override", None) == matter.matter_id:
            raise HTTPException(403, "Report creation requires membership in this matter's review team.")
        actor = app_context.auth_context(request).principal_id
        try:
            active = app_context.bench.report_compilation.jobs.get(matter.matter_id, actor, job) if job else None
            if active and active.state == "succeeded" and active.report_id:
                return post_redirect(
                    f"/matters/{slug}/reports", report=active.report_id,
                    notice="Your draft is ready to read and refine.",
                )
            return app_context.render_report_compilation(
                request, matter, job=active, selected_from=selected_from, error=error,
            )
        except KeyError as exc:
            raise HTTPException(404, "Saved review work not found") from exc
        except WorkspaceProblem as exc:
            return app_context.render_report_compilation(request, matter, error=str(exc), status_code=409)

    @app.post("/matters/{slug}/reports/compile", dependencies=csrf)
    def compile_matter_report(
        request: Request, slug: str, kind: str = Form(..., max_length=24), topic: str = Form("", max_length=500),
        selection: list[str] = Form([]), request_key: str = Form(..., max_length=120),
    ):
        matter = app_context.authorized_matter(request, slug)
        actor = app_context.auth_context(request).principal_id
        try:
            if not 1 <= len(selection) <= 20:
                raise CompilationProblem("Choose between 1 and 20 items of saved work for this draft.")
            job, _ = app_context.bench.report_compilation.jobs.queue(
                matter.matter_id, actor, kind, topic, selection, request_key
            )
        except (WorkspaceProblem, CompilationProblem) as exc:
            return app_context.render_report_compilation(
                request, matter, kind=kind, topic=topic, selected=selection, error=str(exc), status_code=409
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        app_context.bench.report_compilation.notify()
        app_context.audit(
            request, "report.compile", "success", matter=matter, object_type="report_compilation",
            object_id=job.job_id, details={"state": job.state, "count": len(selection)},
        )
        return post_redirect(f"/matters/{slug}/reports/new", job=job.job_id)

    @app.get("/matters/{slug}/reports/compile/{job_id}/status")
    def compiled_report_status(request: Request, slug: str, job_id: str):
        matter = app_context.authorized_matter(request, slug)
        actor = app_context.auth_context(request).principal_id
        try:
            job = app_context.bench.report_compilation.jobs.get(matter.matter_id, actor, job_id)
        except KeyError as exc:
            raise HTTPException(404, "Report preparation not found") from exc
        target = query_url(f"/matters/{slug}/reports/new", job=job.job_id)
        message = job.message
        if job.state == "succeeded":
            if job.report_id:
                target = query_url(f"/matters/{slug}/reports", report=job.report_id)
            else:
                message = "This draft was deleted. Retry to create another draft."
        return JSONResponse({
            "state": job.state, "message": message, "result_url": target,
            "terminal": job.state in {"succeeded", "failed", "cancelled"},
        }, headers={"Cache-Control": "no-store"})

    @app.post("/matters/{slug}/reports/compile/{job_id}/{action}", dependencies=csrf)
    def change_compiled_report(
        request: Request, slug: str, job_id: str, action: Literal["cancel", "retry"],
    ):
        matter = app_context.authorized_matter(request, slug)
        actor = app_context.auth_context(request).principal_id
        jobs = app_context.bench.report_compilation.jobs
        change = jobs.retry if action == "retry" else jobs.cancel
        try:
            job = change(matter.matter_id, actor, job_id)
        except KeyError as exc:
            raise HTTPException(404, "Report preparation not found") from exc
        except CompilationProblem as exc:
            return app_context.render_report_compilation(request, matter, error=str(exc), status_code=409)
        app_context.audit(
            request, f"report.{action}", "success", matter=matter, object_type="report_compilation",
            object_id=job.job_id, details={"state": job.state},
        )
        if action == "retry":
            app_context.bench.report_compilation.notify()
        return post_redirect(f"/matters/{slug}/reports/new", job=job_id)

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
            workspace = app_context.bench.workspace
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            read_actor_id = matter.owner_id if administrator_override else context.principal_id
            reports = workspace.reports(matter.matter_id, read_actor_id)
            active_report = (
                workspace.report(matter.matter_id, report)
                if report
                else (reports[0] if reports else None)
            )
            sections = (
                workspace.report_sections(
                    matter.matter_id, active_report.report_id
                )
                if active_report is not None
                else ()
            )
            citations = {
                section.section_id: workspace.report_citations(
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
            notebook_items = workspace.all_notebook_items(
                matter.matter_id,
                read_actor_id,
                include_dismissed=False,
                limit=250,
            )
            findings = tuple(
                item
                for item in workspace.review_findings(matter.matter_id)
                if item.status != "dismissed"
            )
            clips: list[dict[str, object]] = []
            for document in store.documents.values():
                if not is_media_type(document.media_type):
                    continue
                for clip in workspace.media_clips(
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
            workspace.record_matter_activity(
                matter.matter_id,
                context.principal_id,
                "report",
                active_report.report_id if active_report is not None else "reports",
            )
        app_context.audit(
            request, "report.open", "success", matter=matter,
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
                "compilation_jobs": () if administrator_override else app_context.bench.report_compilation.jobs.list(
                    matter.matter_id, context.principal_id, actionable_only=True
                ),
            },
        )

    @app.post("/matters/{slug}/reports", dependencies=csrf)
    def create_matter_report(
        request: Request, slug: str, title: str = Form(..., max_length=200),
        purpose: str = Form("", max_length=2_000),
    ):
        actor = app_context.auth_context(request).principal_id
        matter = app_context.authorized_matter(request, slug)
        try:
            created = app_context.bench.workspace.create_report(matter.matter_id, actor, title, purpose)
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        except WorkspaceProblem as exc:
            return post_redirect(f"/matters/{slug}/reports", error=str(exc))
        app_context.audit(
            request, "report.create", "success", matter=matter,
            object_type="report", object_id=created.report_id,
        )
        return post_redirect(f"/matters/{slug}/reports", report=created.report_id, notice="Report draft created")

    @app.post("/matters/{slug}/reports/{report_id}", dependencies=csrf)
    def update_matter_report(
        request: Request, slug: str, report_id: str, title: str = Form(..., max_length=200),
        purpose: str = Form("", max_length=2_000), status: str = Form("draft", max_length=16),
        expected_updated_at: str = Form("", max_length=64),
    ):
        actor = app_context.auth_context(request).principal_id
        matter = app_context.authorized_matter(request, slug)
        draft = dict(title=title, purpose=purpose, status=status)
        try:
            updated = app_context.bench.workspace.update_report(
                matter.matter_id, report_id, actor, expected_updated_at=expected_updated_at, **draft,
            )
        except (KeyError, WorkspaceProblem) as exc:
            return _edit_problem(app_context, request, slug, report_id, exc, mode="header", draft=draft)
        app_context.audit(
            request, "report.update", "success", matter=matter, object_type="report",
            object_id=updated.report_id, details={"state": updated.status},
        )
        return post_redirect(f"/matters/{slug}/reports", report=report_id, notice="Report details saved")

    @app.post("/matters/{slug}/reports/{report_id}/sections", dependencies=csrf)
    def add_manual_report_section(
        request: Request, slug: str, report_id: str,
        heading: str = Form(..., max_length=200), body: str = Form("", max_length=50_000),
        expected_status: str = Form("", max_length=16),
    ):
        return _write_section(app_context, request, slug, report_id, dict(heading=heading, body=body), expected_status)

    @app.post("/matters/{slug}/reports/{report_id}/from-{origin}/{origin_id}", dependencies=csrf)
    def add_report_material(
        request: Request, slug: str, report_id: str, origin: Literal["notebook", "finding", "clip"],
        origin_id: str, expected_status: str = Form("", max_length=16),
    ):
        actor = app_context.auth_context(request).principal_id
        matter = app_context.authorized_matter(request, slug)
        add = {
            "notebook": app_context.bench.add_notebook_item_to_report,
            "finding": app_context.bench.add_finding_to_report,
            "clip": app_context.bench.add_media_clip_to_report,
        }[origin]
        try:
            section = add(matter, actor, report_id, origin_id, expected_status=expected_status)
        except KeyError as exc:
            raise HTTPException(404, "Report material not found") from exc
        except WorkspaceProblem as exc:
            return _edit_problem(app_context, request, slug, report_id, exc)
        return _section_saved(
            app_context, request, matter, section, "report.material_add", "Cited material added to report",
            details={"type": "media_clip" if origin == "clip" else origin},
        )

    @app.post("/matters/{slug}/reports/{report_id}/from-answer/{conversation_id}/{message_id}", dependencies=csrf)
    def add_answer_report_material(
        request: Request, slug: str, report_id: str, conversation_id: str, message_id: str,
        expected_status: str = Form("", max_length=16),
    ):
        actor = app_context.auth_context(request).principal_id
        matter = app_context.authorized_matter(request, slug)
        try:
            section = app_context.bench.add_answer_to_report(
                matter, actor, report_id, conversation_id, message_id, expected_status=expected_status,
            )
        except KeyError as exc:
            raise HTTPException(404, "Answer or report not found") from exc
        except WorkspaceProblem as exc:
            return _edit_problem(app_context, request, slug, report_id, exc)
        return _section_saved(
            app_context, request, matter, section, "report.answer_add", "Answer and its current citations added to report",
        )

    @app.post("/matters/{slug}/reports/{report_id}/sections/{section_id}", dependencies=csrf)
    def update_matter_report_section(
        request: Request, slug: str, report_id: str, section_id: str,
        heading: str = Form(..., max_length=200), body: str = Form("", max_length=50_000),
        expected_updated_at: str = Form("", max_length=64), expected_status: str = Form("", max_length=16),
    ):
        return _write_section(
            app_context, request, slug, report_id, dict(heading=heading, body=body), expected_status,
            section_id=section_id, expected_updated_at=expected_updated_at,
        )

    @app.post("/matters/{slug}/reports/{report_id}/sections/{section_id}/move", dependencies=csrf)
    def move_matter_report_section(
        request: Request, slug: str, report_id: str, section_id: str,
        direction: str = Form(..., max_length=8), expected_updated_at: str = Form("", max_length=64),
    ):
        actor = app_context.auth_context(request).principal_id
        matter = app_context.authorized_matter(request, slug)
        try:
            app_context.bench.workspace.move_report_section(
                matter.matter_id, report_id, section_id, actor, direction, expected_updated_at=expected_updated_at,
            )
        except KeyError as exc:
            raise HTTPException(404, "Report section not found") from exc
        except WorkspaceProblem as exc:
            return _edit_problem(app_context, request, slug, report_id, exc)
        return post_redirect(f"/matters/{slug}/reports", report=report_id, fragment=f"#{section_id}")

    @app.post("/matters/{slug}/reports/{report_id}/sections/{section_id}/delete", dependencies=csrf)
    def delete_matter_report_section(
        request: Request, slug: str, report_id: str, section_id: str,
        expected_updated_at: str = Form("", max_length=64), expected_status: str = Form("", max_length=16),
    ):
        actor = app_context.auth_context(request).principal_id
        matter = app_context.authorized_matter(request, slug)
        try:
            app_context.bench.workspace.delete_report_section(
                matter.matter_id, report_id, section_id, actor, expected_updated_at=expected_updated_at,
                expected_status=expected_status,
            )
        except KeyError as exc:
            raise HTTPException(404, "Report section not found") from exc
        except WorkspaceProblem as exc:
            return app_context.report_edit_recovery(request, slug, report_id, error=str(exc))
        app_context.audit(
            request, "report.section_delete", "success", matter=matter,
            object_type="report_section", object_id=section_id, details={"state": "deleted"},
        )
        return post_redirect(f"/matters/{slug}/reports", report=report_id, notice="Section removed")

    @app.post("/matters/{slug}/reports/{report_id}/delete", dependencies=csrf)
    def delete_matter_report(
        request: Request, slug: str, report_id: str, expected_updated_at: str = Form("", max_length=64),
    ):
        actor = app_context.auth_context(request).principal_id
        matter = app_context.authorized_matter(request, slug)
        try:
            deleted = app_context.bench.workspace.delete_report(
                matter.matter_id, report_id, actor, expected_updated_at=expected_updated_at,
            )
        except KeyError as exc:
            raise HTTPException(404, "Report not found") from exc
        except WorkspaceProblem as exc:
            return app_context.report_edit_recovery(request, slug, report_id, error=str(exc))
        app_context.audit(
            request, "report.delete", "success", matter=matter, object_type="report",
            object_id=deleted.report_id, details={"state": "deleted"},
        )
        return post_redirect(f"/matters/{slug}/reports", notice="Report deleted")

    @app.get("/matters/{slug}/reports/{report_id}/export",
             dependencies=[Depends(app_context.require_matter_response_lease)])
    def export_matter_report(
        request: Request, slug: str, report_id: str,
        format_name: str = Query("docx", alias="format", pattern="^(docx|markdown)$"),
    ):
        app_context.auth_context(request)
        workspace = app_context.bench.workspace
        try:
            matter = app_context.response_lease_matter(request, slug)
            report = workspace.report(matter.matter_id, report_id)
            entries = tuple(
                (section, workspace.report_citations(matter.matter_id, report_id, section.section_id))
                for section in workspace.report_sections(matter.matter_id, report_id)
            )
            artifact = app_context.bench.export_report_work_product(matter, report, entries, format_name)
        except KeyError as exc:
            raise HTTPException(404, "Report not found") from exc
        except ExportProblem as exc:
            return PlainTextResponse(str(exc), status_code=400)
        app_context.audit(
            request, "report.export", "success", matter=matter, object_type="report",
            object_id=report.report_id, details={"format": format_name, "count": len(entries)},
        )
        return app_context.download_response(request, artifact)

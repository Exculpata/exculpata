"""Report bindings for the local review workspace."""
from __future__ import annotations

import uuid
from typing import Mapping
from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from .store_records import (
    MatterRecord,
    WorkspaceProblem,
    ReportEditConflict,
    is_full_text_synthesis,
)


def build_report_bindings(
    *, _query_url, audit, auth_context, authorized_matter, base_context, bench, templates,
):
    def report_citation_hrefs(matter: MatterRecord, citations) -> dict[str, str]:
        hrefs: dict[str, str] = {}
        store = bench.source_store(matter)
        for citation in citations:
            hrefs[citation.citation_id] = ""
            if citation.kind == "media_clip":
                try:
                    document = store.get(citation.document_id)
                    if document.version_id != citation.source_version_id:
                        raise KeyError(citation.document_id)
                    token = store.action_token(document)
                    hrefs[citation.citation_id] = (
                        f"/matters/{matter.slug}/sources/{token}?"
                        f"start_ms={citation.start_ms}#transcript-segments"
                    )
                except KeyError:
                    pass
            elif citation.support_token:
                hrefs[citation.citation_id] = (
                    f"/matters/{matter.slug}?support={citation.support_token}#support-pane"
                )
        return hrefs

    def report_edit_recovery(
        request: Request, slug: str, report_id: str, *, error: str,
        mode: str = "info", section_id: str = "",
        draft: Mapping[str, object] | None = None, status_code: int = 409,
    ):
        matter = authorized_matter(request, slug)
        try:
            current_report = bench.workspace.report(matter.matter_id, report_id)
            sections = bench.workspace.report_sections(matter.matter_id, report_id)
        except KeyError:
            current_report, sections = None, ()
            error = "This Report was deleted. Your unsaved text is below." if draft else "This Report is no longer available."
        current_section = next((item for item in sections if item.section_id == section_id), None)
        if mode == "section" and current_report is not None and current_section is None:
            error = "This section was deleted. Your unsaved text is below."
        citations = bench.workspace.report_citations(matter.matter_id, report_id, section_id) if current_section else ()
        # Recheck access before showing current work or a submitted draft.
        matter = authorized_matter(request, slug)
        return templates.TemplateResponse(
            request=request, name="workbench_report_edit_recovery.html",
            context={
                **base_context(request, matter), "matter": matter,
                "report": current_report, "section": current_section,
                "sections": sections, "citations": citations,
                "citation_hrefs": report_citation_hrefs(matter, citations) if citations else {},
                "mode": mode, "draft": draft, "error": error,
                "header_revision": current_report.updated_at if current_report else "",
                "section_revision": current_section.updated_at if current_section else "",
                "can_save": current_report is not None and (mode != "section" or current_section is not None),
            }, status_code=status_code, headers={"Cache-Control": "no-store"},
        )

    report_labels = {"timeline": "Timeline", "entities": "People, places & things", "topic": "Topic brief"}

    def report_work_choices(matter, actor, selected_from=""):
        choices = []
        defaults = []
        if bench.workspace.all_notebook_items(matter.matter_id, actor, include_dismissed=False, limit=1):
            choices.append({"value": "notes:active", "title": "Team review notes", "description": "Your saved observations, people, places, events, and open questions"})
            defaults.append("notes:active")
        with bench.workspace.entity_repository().reading(matter.matter_id, actor) as repo:
            for key, label, sql in (
                ("confirmed", "Confirmed people, places and other entities",
                 "SELECT 1 FROM workbench_entity WHERE matter_id=? AND status='confirmed' LIMIT 1"),
                ("events", "Confirmed events and attributed accounts",
                 "SELECT 1 FROM workbench_assertion WHERE matter_id=? AND status='confirmed' AND record_type='event' LIMIT 1"),
            ):
                if repo.connection.execute(sql, (matter.matter_id,)).fetchone():
                    choices.append(dict(value=f"memory:{key}", title=label,
                                        description="Reviewer annotations with separately checked source references"))
        research = [item for item in bench.workspace.research_jobs(matter.matter_id, actor)
                    if item.state == "succeeded" and not is_full_text_synthesis(item.plan, item.result)]
        for index, item in enumerate(research[:15]):
            choices.append({"value": f"research:{item.job_id}", "title": item.title, "description": "AI investigation · saved findings and gaps"})
            if index == 0:
                defaults.append(f"research:{item.job_id}")
        for conversation in bench.workspace.conversations(matter.matter_id, include_archived=False)[:15]:
            with bench.workspace._lock:
                found = bench.workspace.connection.execute("SELECT 1 FROM workbench_message WHERE conversation_id=? AND role='assistant' LIMIT 1", (conversation.conversation_id,)).fetchone()
            if found:
                choices.append({"value": f"conversation:{conversation.conversation_id}", "title": conversation.title, "description": "AI conversation · saved answers and team context"})
                if not any(value.startswith("conversation:") for value in defaults):
                    defaults.append(f"conversation:{conversation.conversation_id}")
        for run in bench.workspace.review_runs(matter.matter_id, actor, limit=15):
            if run.state == "succeeded":
                criterion = bench.workspace.review_criterion(matter.matter_id, run.criterion_id)
                choices.append({"value": f"review:{run.run_id}", "title": criterion.title, "description": "Source check · machine screening and human decisions"})
        if selected_from:
            if selected_from not in {item["value"] for item in choices}:
                source, _, identifier = selected_from.partition(":")
                if source == "conversation":
                    record = bench.workspace.get_conversation_any(matter.matter_id, identifier)
                    title = record.title
                elif source == "research":
                    record = bench.workspace.research_job(matter.matter_id, actor, identifier)
                    if is_full_text_synthesis(record.plan, record.result):
                        raise WorkspaceProblem("Export this full-text synthesis directly. Copying it into a Report is not supported yet.")
                    if record.state != "succeeded":
                        raise WorkspaceProblem("That investigation has not finished yet.")
                    title = record.title
                elif source == "note":
                    record = bench.workspace.notebook_item(matter.matter_id, actor, identifier)
                    title = record.title
                elif source == "review":
                    record = bench.workspace.review_run(matter.matter_id, actor, identifier)
                    title = bench.workspace.review_criterion(matter.matter_id, record.criterion_id).title
                else:
                    raise WorkspaceProblem("Choose saved work from this matter.")
                choices.insert(0, {"value": selected_from, "title": title, "description": "The saved work you were reviewing"})
            defaults = [selected_from]
        return choices, defaults

    def render_report_compilation(request, matter, *, job=None, kind="timeline", topic="", selected_from="", selected=None, error="", status_code=200):
        actor = auth_context(request).principal_id
        choices, defaults = report_work_choices(matter, actor, selected_from) if job is None else ([], [])
        return templates.TemplateResponse(request=request, name="workbench_report_compile.html",
            context={**base_context(request, matter), "show_assistant_dock": False,
                     "matter": matter, "active_job": job, "report_labels": report_labels,
                     "kind": kind, "topic": topic, "choices": choices,
                     "selected": defaults if selected is None else selected, "error": error,
                     "request_key": "report-request-" + uuid.uuid4().hex},
            status_code=status_code, headers={"Cache-Control": "no-store"})

    def add_report_material(
        request: Request,
        slug: str,
        report_id: str,
        origin: str,
        origin_id: str,
        expected_status: str,
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            if origin == "notebook":
                section = bench.add_notebook_item_to_report(
                    matter, context.principal_id, report_id, origin_id, expected_status=expected_status
                )
            elif origin == "finding":
                section = bench.add_finding_to_report(
                    matter, context.principal_id, report_id, origin_id, expected_status=expected_status
                )
            elif origin == "media_clip":
                section = bench.add_media_clip_to_report(
                    matter, context.principal_id, report_id, origin_id, expected_status=expected_status
                )
            else:
                raise KeyError(origin_id)
        except KeyError as exc:
            raise HTTPException(404, "Report material not found") from exc
        except WorkspaceProblem as exc:
            return report_edit_recovery(request, slug, report_id, error=str(exc),
                                        status_code=409 if isinstance(exc, ReportEditConflict) else 400)
        audit(
            request,
            "report.material_add",
            "success",
            context=context,
            matter=matter,
            object_type="report_section",
            object_id=section.section_id,
            details={"type": origin},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/reports",
                report=report_id,
                notice="Cited material added to report",
            )
            + f"#{section.section_id}",
            status_code=303,
        )

    return (
        add_report_material, render_report_compilation, report_citation_hrefs, report_edit_recovery,
        report_labels, report_work_choices,
    )

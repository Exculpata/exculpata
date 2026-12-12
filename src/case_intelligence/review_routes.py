"""Review routes for the local review workspace."""
from __future__ import annotations

from .investigation_planner import PLANNER_VERSION
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from typing import Mapping
from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from .full_text_review import FullTextReviewLedger
from .report_review_basis import research_sections, review_sections
from .workspace_store import (
    MatterRecord,
    ResearchJobRecord,
    ReviewRunRecord,
    WorkspaceProblem,
    ReviewDecisionConflict,
    is_full_text_synthesis,
)
from .workflow_jobs import WorkflowFailure
from .work_product_exports import ExportProblem, export_full_review, validate_research_basis


def install_review_routes(
    app, *, _entity_context_href, _query_url, _source_review_return_href, audit, auth_context,
    authorized_matter, base_context, bench, download_response, matter_readiness_projection,
    open_text_export, require_csrf, require_matter_response_lease, response_lease_matter,
    stream_text_ledger, templates, transfer_matter_response_lease,
):
    def workflow_eta_projection(
        *, state: str, started_at: str | None, completed: int, total: int, unit: str
    ) -> dict[str, object]:
        if state == "queued":
            return {
                "eta_seconds": None,
                "eta_label": "Waiting for earlier saved work to finish.",
                "throughput_per_minute": None,
            }
        if state != "running":
            return {
                "eta_seconds": 0 if state == "succeeded" else None,
                "eta_label": "Complete." if state == "succeeded" else "",
                "throughput_per_minute": None,
            }
        if not started_at or completed <= 0 or total <= completed:
            return {
                "eta_seconds": None,
                "eta_label": f"Estimating after the first {unit} completes…",
                "throughput_per_minute": None,
            }
        try:
            started = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        except ValueError:
            return {
                "eta_seconds": None,
                "eta_label": "Calculating remaining time…",
                "throughput_per_minute": None,
            }
        elapsed = max((datetime.now(timezone.utc) - started).total_seconds(), 1.0)
        seconds = min(round((elapsed / completed) * (total - completed)), 2_592_000)
        rate = round((completed / elapsed) * 60, 2)
        if seconds < 60:
            duration = "less than a minute"
        elif seconds < 3_600:
            minutes = max(round(seconds / 60), 1)
            duration = f"about {minutes:,} minute{'s' if minutes != 1 else ''}"
        elif seconds < 86_400:
            hours = max(round(seconds / 3_600), 1)
            duration = f"about {hours:,} hour{'s' if hours != 1 else ''}"
        else:
            days = max(round(seconds / 86_400), 1)
            duration = f"about {days:,} day{'s' if days != 1 else ''}"
        return {
            "eta_seconds": seconds,
            "eta_label": f"Estimated remaining: {duration} · {rate:g} {unit}s/min",
            "throughput_per_minute": rate,
        }

    def research_status_projection(
        matter: MatterRecord, job: ResearchJobRecord, *, origin: str = ""
    ) -> dict[str, object]:
        progress = (
            round((job.completed_steps / job.total_steps) * 100)
            if job.total_steps else 0
        )
        eta = workflow_eta_projection(
            state=job.state,
            started_at=job.started_at,
            completed=job.completed_steps,
            total=job.total_steps,
            unit="step",
        )
        result_url = _query_url(
            f"/matters/{matter.slug}/research", job=job.job_id
        )
        if job.conversation_id and job.state == "succeeded":
            result_url = (
                f"/matters/{matter.slug}?conversation={job.conversation_id}#latest"
            )
        return {
            "job_id": job.job_id,
            "state": job.state,
            "stage": job.stage,
            "message": job.message,
            "completed_steps": job.completed_steps,
            "total_steps": job.total_steps,
            "progress_percent": progress,
            "review_budget": job.review_budget,
            "review_budget_description": job.review_budget_description,
            "candidate_count": job.candidate_count,
            "evidence_count": job.evidence_count,
            **eta,
            "terminal": job.state in {"succeeded", "failed", "cancelled"},
            "result_url": _entity_context_href(result_url, origin),
        }

    @app.get("/matters/{slug}/research", response_class=HTMLResponse,
             dependencies=[Depends(require_matter_response_lease)])
    def matter_research(
        request: Request,
        slug: str,
        job: str = Query("", max_length=80),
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
            read_actor = matter.owner_id if administrator_override else context.principal_id
            jobs = bench.workspace.research_jobs(matter.matter_id, read_actor)
            active = (
                bench.workspace.research_job(matter.matter_id, read_actor, job)
                if job else (jobs[0] if jobs else None)
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter or research run not found") from exc
        if not administrator_override:
            bench.workspace.record_matter_activity(
                matter.matter_id,
                context.principal_id,
                "analysis",
                active.job_id if active else matter.matter_id,
            )
        audit(
            request, "research.open", "success", context=context, matter=matter,
            object_type="research_job", object_id=active.job_id if active else None,
        )
        research_stale = False
        rebuild_options = []
        full_text_synthesis = bool(active and is_full_text_synthesis(active.plan, active.result))
        if active and (active.plan.get("planner_version") == PLANNER_VERSION or is_full_text_synthesis(active.plan, active.result)):
            research_stale = bench._research_checkpoint_stale(matter, active)
            if research_stale:
                try:
                    scope_available = active.source_set_id is None or bool(bench.workspace.source_set_document_ids(matter.matter_id, active.source_set_id))
                except KeyError:
                    scope_available = False
                if scope_available and active.plan.get("planner_version") == PLANNER_VERSION and active.state in {"succeeded", "failed", "cancelled"}:
                    limits = active.plan["budget"]["effective"]
                    spent = len(active.result.get("passes", [])) + int(active.result.get("discarded_passes", 0))
                    elapsed = float(active.result.get("search_elapsed_seconds", 0))
                    rebuild_options = [count for count in range(6)
                                       if spent < limits["passes"] + count <= 15
                                       and elapsed < limits["search_seconds"] + count * 180 <= 2700]
                active = replace(active, result={"budget": active.review_budget})
        full_text_input = None
        if active and is_full_text_synthesis(active.plan, active.result) and not research_stale:
            from .full_text_synthesis import validate_prepared
            try:
                full_text_input = validate_prepared(active.result)
            except (ValueError, KeyError, TypeError):
                research_stale = True
                active = replace(active, result={})
        research_synthesis = None
        research_synthesis_invalid = False
        if active and active.state == "succeeded" and not research_stale:
            try:
                # Validate raw legacy and current results before presentation,
                # as exports and Report copies do. Normalization must not make
                # inconsistent saved summaries or per-search findings visible.
                validate_research_basis(matter, active)
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, ExportProblem):
                research_synthesis_invalid = True
                active = replace(active, result={"budget": active.review_budget})
                full_text_input = None
        if active and active.result.get("hierarchical_synthesis") is not None:
            from .hierarchical_synthesis import validate_state, completion_receipt
            try:
                saved = active.result["hierarchical_synthesis"]
                ledger, findings = validate_state(saved, active.result.get("passes", []),
                    active.result.get("evidence", []), final=active.state == "succeeded")
                research_synthesis = {**saved, **completion_receipt(saved, findings, ledger)}
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, ExportProblem):
                research_synthesis_invalid = True
        response = templates.TemplateResponse(
            request=request,
            name="workbench_research.html",
            context={
                **base_context(request, matter, readiness=readiness),
                "matter": matter,
                "readiness": readiness,
                "review_mode": "research",
                "research_jobs": jobs,
                "active_research": active,
                "research_stale": research_stale,
                "research_synthesis": research_synthesis,
                "research_synthesis_invalid": research_synthesis_invalid,
                "full_text_input": full_text_input,
                "full_text_synthesis": full_text_synthesis,
                "rebuild_options": rebuild_options,
                "notice": notice,
                "error": error,
            },
            headers={"Cache-Control": "no-store"},
        )
        # Rendering may overlap a membership or source change. Check the actual
        # viewer again before returning source-bearing HTML.
        authorized_matter(request, slug)
        if full_text_input:
            try:
                with bench.source_store(matter).mutation_guard():
                    bench._validate_full_text_synthesis_sources(matter, active.result)
                    authorized_matter(request, slug)
            except (WorkspaceProblem, WorkflowFailure, ValueError, KeyError, TypeError) as exc:
                raise HTTPException(409, "The synthesis sources changed. Reload the saved review.") from exc
        return transfer_matter_response_lease(request, response)

    @app.post(
        "/matters/{slug}/research",
        dependencies=[Depends(require_csrf)],
    )
    def create_research(
        request: Request,
        slug: str,
        title: str = Form(..., max_length=160),
        question: str = Form(..., max_length=2_000),
        request_key: str = Form(..., max_length=80),
        source_set: str = Form("", max_length=80),
        conversation: str = Form("", max_length=80),
    ):
        context = auth_context(request)
        origin = _source_review_return_href(slug, request.query_params.get("entity_return_to", ""))
        try:
            matter = authorized_matter(request, slug)
            readiness = bench.workspace.matter_readiness(matter.matter_id)
            if not readiness.can_query:
                raise WorkspaceProblem(
                    "A broader investigation needs at least one searchable source and no active preparation."
                )
            if not bench.generator.available:
                raise WorkspaceProblem(
                    "Automatic answering is unavailable. Search and source review still work."
                )
            active_conversation = bench.workspace.get_conversation(
                matter.matter_id, conversation or None
            )
            research, created = bench.workspace.queue_research_job(
                matter.matter_id,
                context.principal_id,
                question,
                title,
                request_key,
                source_set or None,
                conversation_id=active_conversation.conversation_id,
            )
        except (WorkspaceProblem, KeyError) as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/research", error=str(exc), entity_return_to=origin), status_code=303
            )
        if bench.research is not None:
            bench.research.notify()
        audit(
            request, "research.create", "success", context=context, matter=matter,
            object_type="research_job", object_id=research.job_id,
            details={"created": created, "state": research.state},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}",
                conversation=active_conversation.conversation_id,
                notice="Broader investigation saved in this conversation",
                entity_return_to=origin,
            ),
            status_code=303,
        )

    @app.get("/matters/{slug}/research/{job_id}/status")
    def research_status(request: Request, slug: str, job_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            actor = context.principal_id
            job = bench.workspace.research_job(
                matter.matter_id,
                actor,
                job_id,
                administrator_override=administrator_override,
            )
        except KeyError as exc:
            raise HTTPException(404, "Research run not found") from exc
        return JSONResponse(
            research_status_projection(matter, job, origin=_source_review_return_href(slug, request.query_params.get("entity_return_to", ""))),
            headers={"Cache-Control": "no-store"},
        )

    @app.post(
        "/matters/{slug}/research/{job_id}/cancel",
        dependencies=[Depends(require_csrf)],
    )
    def cancel_research(request: Request, slug: str, job_id: str):
        context = auth_context(request)
        origin = _source_review_return_href(slug, request.query_params.get("entity_return_to", ""))
        try:
            matter = authorized_matter(request, slug)
            job = bench.workspace.cancel_research_job(
                matter.matter_id, context.principal_id, job_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Research run not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/research", job=job_id, error=str(exc), entity_return_to=origin),
                status_code=303,
            )
        audit(
            request, "research.cancel", "success", context=context, matter=matter,
            object_type="research_job", object_id=job.job_id,
            details={"state": job.state},
        )
        return RedirectResponse(
            _query_url(f"/matters/{slug}/research", job=job.job_id, entity_return_to=origin), status_code=303
        )

    @app.post(
        "/matters/{slug}/research/{job_id}/retry",
        dependencies=[Depends(require_csrf)],
    )
    def retry_research(request: Request, slug: str, job_id: str, additional_passes: int = Form(0), expected_passes: int | None = Form(None)):
        context = auth_context(request)
        origin = _source_review_return_href(slug, request.query_params.get("entity_return_to", ""))
        try:
            matter = authorized_matter(request, slug)
            if not bench.workspace.matter_readiness(matter.matter_id).can_query:
                raise WorkspaceProblem("No source is searchable for this research run yet.")
            # Freeze sources before the store takes its transaction lock, so
            # locator validation and recovery admission share one boundary.
            source_store = bench.source_store(matter)
            with source_store.mutation_guard():
                current = bench.workspace.research_job(matter.matter_id, context.principal_id, job_id)
                full_text_validator = None
                if is_full_text_synthesis(current.plan, current.result):
                    from .full_text_synthesis import validate_job_input
                    validate_job_input(current)
                    bench._validate_full_text_synthesis_sources(matter, current.result)
                    service = bench._full_text_synthesis_service(matter)
                    full_text_validator = lambda value: service.repository.validate_locked(
                        matter.matter_id, context.principal_id, value.result["full_text_synthesis_input"])
                job = bench.workspace.retry_research_job(
                    matter.matter_id, context.principal_id, job_id,
                    additional_passes=additional_passes, expected_passes=expected_passes,
                    checkpoint_is_stale=lambda current: bench._research_checkpoint_stale(matter, current, source_store),
                    validate_locked=full_text_validator,
                )
        except KeyError as exc:
            raise HTTPException(404, "Research run not found") from exc
        except (WorkspaceProblem, WorkflowFailure, ValueError) as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/research", job=job_id, error=str(exc), entity_return_to=origin),
                status_code=303,
            )
        if bench.research is not None:
            bench.research.notify()
        audit(
            request, "research.retry", "success", context=context, matter=matter,
            object_type="research_job", object_id=job.job_id,
            details={"state": job.state, "count": additional_passes},
        )
        return RedirectResponse(
            _query_url(f"/matters/{slug}/research", job=job.job_id, entity_return_to=origin), status_code=303
        )

    @app.get(
        "/matters/{slug}/research/{job_id}/export",
        dependencies=[Depends(require_matter_response_lease)],
    )
    def export_research_run(
        request: Request,
        slug: str,
        job_id: str,
        format_name: str = Query("docx", alias="format", pattern="^(docx|markdown|json)$"),
    ):
        context = auth_context(request)
        try:
            matter = response_lease_matter(request, slug)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            actor = context.principal_id
            job = bench.workspace.research_job(
                matter.matter_id,
                actor,
                job_id,
                administrator_override=administrator_override,
            )
            if job.state != "succeeded":
                raise WorkspaceProblem("This research run is not ready to export.")
            artifact = bench.export_research_work_product(
                matter, job, format_name
            )
            if is_full_text_synthesis(job.plan, job.result):
                authorized_matter(request, slug)
                with bench.source_store(matter).mutation_guard():
                    bench._validate_full_text_synthesis_sources(matter, job.result)
                    authorized_matter(request, slug)
        except KeyError as exc:
            raise HTTPException(404, "Research run not found") from exc
        except (WorkspaceProblem, ExportProblem, WorkflowFailure, ValueError) as exc:
            raise HTTPException(409, str(exc)) from exc
        audit(
            request, "research.export", "success", context=context, matter=matter,
            object_type="research_job", object_id=job.job_id,
            details={"format": format_name},
        )
        return download_response(request, artifact)

    @app.post(
        "/matters/{slug}/research/{job_id}/report",
        dependencies=[Depends(require_csrf)],
    )
    def research_to_report(request: Request, slug: str, job_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            job = bench.workspace.research_job(
                matter.matter_id, context.principal_id, job_id
            )
            if job.state != "succeeded":
                raise WorkspaceProblem("Research must finish before it can be saved to a report.")
            with bench.source_store(matter).mutation_guard():
                bench._assert_current_research_ledger(matter, job)
                report = bench.workspace.create_report_from_sections(
                    matter.matter_id,
                    context.principal_id,
                    f"Investigation — {job.title}"[:200],
                    f"Research question: {job.question}"[:2_000],
                    origin_id=job.job_id,
                    sections=research_sections(job),
                )
        except KeyError as exc:
            raise HTTPException(404, "Research run not found") from exc
        except (WorkspaceProblem, ExportProblem) as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/research", job=job_id, error=str(exc)),
                status_code=303,
            )
        audit(
            request, "research.report", "success", context=context, matter=matter,
            object_type="report", object_id=report.report_id,
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/reports", report=report.report_id,
                notice="Research brief saved to a new report",
            ),
            status_code=303,
        )

    def review_status_projection(
        matter: MatterRecord, run: ReviewRunRecord
    ) -> dict[str, object]:
        progress = (
            round((run.reviewed_count / run.snapshot_count) * 100)
            if run.snapshot_count else 0
        )
        eta = workflow_eta_projection(
            state=run.state,
            started_at=run.started_at,
            completed=run.reviewed_count,
            total=run.snapshot_count,
            unit="source",
        )
        return {
            "run_id": run.run_id,
            "state": run.state,
            "stage": run.stage,
            "message": run.message,
            "reviewed_count": run.reviewed_count,
            "snapshot_count": run.snapshot_count,
            "progress_percent": progress,
            "included_count": run.included_count,
            "excluded_count": run.excluded_count,
            "attention_count": run.attention_count,
            **eta,
            "terminal": run.state in {"succeeded", "failed", "cancelled"},
            "result_url": _query_url(
                f"/matters/{matter.slug}/full-review",
                criterion=run.criterion_id,
                run=run.run_id,
            ),
        }

    def decision_reviewer_name(decision) -> str:
        if decision is None or not decision.reviewed_by:
            return ""
        try:
            return bench.workspace.get_principal(decision.reviewed_by).display_name
        except KeyError:
            return "Case-team member"

    def hydrate_selected_review_decision(matter, run, decision):
        if decision is None:
            return decision, ""
        try:
            return bench._hydrate_full_text_export_decisions(matter, run, (decision,))[0], ""
        except ExportProblem:
            return replace(decision, citations=()), (
                "Supporting passages are unavailable or changed. "
                "Open the source and rerun the check before relying on this decision."
            )

    def review_decision_recovery(
        request: Request, slug: str, run_id: str, document_id: str, *,
        error: str, draft: Mapping[str, object], status_code: int = 409,
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        try:
            run = bench.workspace.review_run(matter.matter_id, context.principal_id, run_id)
            decision = bench.workspace.review_decision(matter.matter_id, context.principal_id, run_id, document_id)
        except KeyError:
            run, decision = None, None
            error = "This source review is no longer available. Copy your unsaved note before leaving."
        matter = authorized_matter(request, slug)
        decision, citation_error = hydrate_selected_review_decision(matter, run, decision)
        return templates.TemplateResponse(
            request=request, name="workbench_review_decision_recovery.html",
            context={
                **base_context(request, matter), "matter": matter, "active_run": run,
                "selected_decision": decision, "draft": draft, "error": error,
                "reviewer_name": decision_reviewer_name(decision),
                "citation_error": citation_error,
                "expected_updated_at": decision.updated_at if decision else "",
                "can_save": decision is not None and decision.machine_decision != "pending",
            }, status_code=status_code, headers={"Cache-Control": "no-store"},
        )

    @app.get("/matters/{slug}/full-review", response_class=HTMLResponse)
    def matter_full_review(
        request: Request,
        slug: str,
        criterion: str = Query("", max_length=80),
        run: str = Query("", max_length=80),
        decision: str = Query("", max_length=24),
        validation: bool = Query(False),
        page: int = Query(1, ge=1, le=100_000),
        source: str = Query("", max_length=100),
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
            read_actor = matter.owner_id if administrator_override else context.principal_id
            criteria = bench.workspace.review_criteria(matter.matter_id, read_actor)
            active_criterion = (
                bench.workspace.review_criterion(matter.matter_id, criterion)
                if criterion else (criteria[0] if criteria else None)
            )
            active_version = (
                bench.workspace.review_criterion_version(
                    matter.matter_id, active_criterion.current_version_id
                ) if active_criterion else None
            )
            runs = bench.workspace.review_runs(matter.matter_id, read_actor)
            if active_criterion:
                runs = tuple(item for item in runs if item.criterion_id == active_criterion.criterion_id)
            active_run = (
                bench.workspace.review_run(matter.matter_id, read_actor, run)
                if run else (runs[0] if runs else None)
            )
            if active_run and active_criterion and active_run.criterion_id != active_criterion.criterion_id:
                raise KeyError(run)
            decision_page = (
                bench.workspace.review_decisions(
                    matter.matter_id,
                    read_actor,
                    active_run.run_id,
                    page=page,
                    page_size=50,
                    decision_filter=decision,
                    validation_only=validation,
                ) if active_run else None
            )
            selected_decision = (
                bench.workspace.review_decision(
                    matter.matter_id, read_actor, active_run.run_id, source
                ) if active_run and source else None
            )
            selected_decision, citation_error = hydrate_selected_review_decision(
                matter, active_run, selected_decision
            )
            metrics = (
                bench.workspace.review_validation_metrics(
                    matter.matter_id, read_actor, active_run.run_id
                ) if active_run else {}
            )
            source_sets = bench.workspace.source_sets(matter.matter_id)
        except (KeyError, WorkspaceProblem) as exc:
            raise HTTPException(404, "Matter, criterion, review run, or source decision not found") from exc
        if not administrator_override:
            bench.workspace.record_matter_activity(
                matter.matter_id,
                context.principal_id,
                "analysis",
                active_run.run_id if active_run else (
                    active_criterion.criterion_id if active_criterion else matter.matter_id
                ),
            )
        audit(
            request, "full_review.open", "success", context=context, matter=matter,
            object_type="review_run", object_id=active_run.run_id if active_run else None,
        )
        synthesis_snapshot, synthesis_unavailable = "", ""
        if (active_run and not administrator_override
                and active_run.state in {"succeeded", "failed", "cancelled"}
                and FullTextReviewLedger(bench.workspace).enabled(active_run.run_id)):
            try:
                captured = bench._full_text_synthesis_service(matter).repository.capture(
                    matter.matter_id, context.principal_id, active_run.run_id)
                synthesis_snapshot = captured["receipt"]["snapshot_digest"]
            except (WorkspaceProblem, ValueError, KeyError) as exc:
                synthesis_unavailable = str(exc)
        return templates.TemplateResponse(
            request=request,
            name="workbench_full_review.html",
            context={
                **base_context(request, matter, readiness=readiness),
                "matter": matter,
                "readiness": readiness,
                "review_mode": "full",
                "criteria": criteria,
                "active_criterion": active_criterion,
                "active_version": active_version,
                "review_runs": runs,
                "text_review_runs": {item.run_id for item in (*runs, *((active_run,) if active_run else ())) if FullTextReviewLedger(bench.workspace).enabled(item.run_id)},
                "active_text_coverage": FullTextReviewLedger(bench.workspace).coverage(
                    matter.matter_id, read_actor, active_run.run_id
                ) if active_run else None,
                "active_run": active_run,
                "synthesis_snapshot": synthesis_snapshot,
                "synthesis_unavailable": synthesis_unavailable,
                "synthesis_request_key": "research-request-" + uuid.uuid4().hex,
                "synthesis_available": bench.generator.available,
                "decision_page": decision_page,
                "selected_decision": selected_decision,
                "reviewer_name": decision_reviewer_name(selected_decision),
                "citation_error": citation_error,
                "validation": metrics,
                "source_sets": source_sets,
                "notice": notice,
                "error": error,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/matters/{slug}/full-review/{run_id}/synthesize",
              dependencies=[Depends(require_csrf)])
    def synthesize_full_text_review(request: Request, slug: str, run_id: str,
            request_key: str = Form(..., max_length=80),
            expected_snapshot: str = Form(..., min_length=64, max_length=64)):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        try:
            job, created = bench.queue_full_text_synthesis(matter, context.principal_id,
                run_id, request_key, expected_snapshot=expected_snapshot)
        except (WorkspaceProblem, WorkflowFailure, ValueError, KeyError) as exc:
            return RedirectResponse(_query_url(f"/matters/{slug}/full-review",
                run=run_id, error=str(exc)), status_code=303)
        if bench.research is not None:
            bench.research.notify()
        audit(request, "full_text.synthesis.create", "success", context=context, matter=matter,
            object_type="research_job", object_id=job.job_id, details={"created": created})
        return RedirectResponse(_query_url(f"/matters/{slug}/research", job=job.job_id), status_code=303)

    @app.post(
        "/matters/{slug}/full-review/criteria",
        dependencies=[Depends(require_csrf)],
    )
    def create_full_review_criterion(
        request: Request,
        slug: str,
        title: str = Form(..., max_length=160),
        instructions: str = Form(..., max_length=8_000),
        include_guidance: str = Form("", max_length=4_000),
        exclude_guidance: str = Form("", max_length=4_000),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            criterion, version = bench.workspace.create_review_criterion(
                matter.matter_id,
                context.principal_id,
                title=title,
                instructions=instructions,
                include_guidance=include_guidance,
                exclude_guidance=exclude_guidance,
            )
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/full-review", error=str(exc)), status_code=303
            )
        audit(
            request, "full_review.criterion_create", "success", context=context,
            matter=matter, object_type="review_criterion", object_id=criterion.criterion_id,
            details={"count": version.version_number},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/full-review", criterion=criterion.criterion_id,
                notice="Criterion v1 saved",
            ), status_code=303
        )

    @app.post(
        "/matters/{slug}/full-review/criteria/{criterion_id}/versions",
        dependencies=[Depends(require_csrf)],
    )
    def version_full_review_criterion(
        request: Request,
        slug: str,
        criterion_id: str,
        title: str = Form(..., max_length=160),
        instructions: str = Form(..., max_length=8_000),
        include_guidance: str = Form("", max_length=4_000),
        exclude_guidance: str = Form("", max_length=4_000),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            version = bench.workspace.add_review_criterion_version(
                matter.matter_id,
                context.principal_id,
                criterion_id,
                title=title,
                instructions=instructions,
                include_guidance=include_guidance,
                exclude_guidance=exclude_guidance,
            )
        except KeyError as exc:
            raise HTTPException(404, "Criterion not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(
                    f"/matters/{slug}/full-review", criterion=criterion_id, error=str(exc)
                ), status_code=303
            )
        audit(
            request, "full_review.criterion_version", "success", context=context,
            matter=matter, object_type="review_criterion", object_id=criterion_id,
            details={"count": version.version_number},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/full-review", criterion=criterion_id,
                notice=f"Criterion v{version.version_number} saved",
            ), status_code=303
        )

    @app.post(
        "/matters/{slug}/full-review/runs",
        dependencies=[Depends(require_csrf)],
    )
    def create_full_review_run(
        request: Request,
        slug: str,
        criterion_version_id: str = Form(..., max_length=80),
        run_kind: str = Form(..., max_length=16),
        source_set: str = Form("", max_length=80),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            readiness = bench.workspace.matter_readiness(matter.matter_id)
            if not readiness.can_query:
                raise WorkspaceProblem(
                    "Checking every source needs at least one searchable source and no active preparation."
                )
            if not bench.generator.available:
                raise WorkspaceProblem("Automatic source checking is unavailable.")
            run = bench.workspace.queue_review_run(
                matter.matter_id,
                context.principal_id,
                criterion_version_id,
                run_kind="full" if run_kind == "full_text" else run_kind,
                review_mode="full_text" if run_kind == "full_text" else "selected_passages",
                source_set_id=source_set or None,
            )
        except KeyError as exc:
            raise HTTPException(404, "Criterion version not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/full-review", error=str(exc)), status_code=303
            )
        if bench.full_review is not None:
            bench.full_review.notify()
        audit(
            request, "full_review.create", "success", context=context, matter=matter,
            object_type="review_run", object_id=run.run_id,
            details={"state": run.state, "count": run.snapshot_count},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/full-review",
                criterion=run.criterion_id,
                run=run.run_id,
            ), status_code=303
        )

    @app.get("/matters/{slug}/full-review/{run_id}/status")
    def full_review_status(request: Request, slug: str, run_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            actor = context.principal_id
            run = bench.workspace.review_run(
                matter.matter_id,
                actor,
                run_id,
                administrator_override=administrator_override,
            )
            text_coverage = FullTextReviewLedger(bench.workspace).coverage(
                matter.matter_id, actor, run.run_id, administrator_override=administrator_override)
        except KeyError as exc:
            raise HTTPException(404, "Review run not found") from exc
        payload = review_status_projection(matter, run)
        payload["text_review"] = text_coverage
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @app.get("/matters/{slug}/full-review/{run_id}/text")
    def full_text_ledger(request: Request, slug: str, run_id: str, after: int = Query(0, ge=0)):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            actor = context.principal_id
            override = getattr(request.state, "administrator_matter_override", None) == matter.matter_id
            run = bench.workspace.review_run(matter.matter_id, actor, run_id, administrator_override=override)
            ledger = FullTextReviewLedger(bench.workspace)
            coverage = ledger.coverage(matter.matter_id, actor, run_id, administrator_override=override)
            if coverage is None:
                raise KeyError(run_id)
            rows = ledger.rows(matter.matter_id, actor, run_id, after=after, limit=100, administrator_override=override)
            for row in rows:
                from .full_text_review import read_locator
                try:
                    row["citation"] = read_locator(row.pop("citation_json"))
                except WorkspaceProblem as exc:
                    row["citation"] = {}
                    row["locator_error"] = str(exc)
            sources = ledger.extraction_rows(matter.matter_id, actor, run_id, administrator_override=override)
        except KeyError as exc:
            raise HTTPException(404, "Text review not found") from exc
        audit(request, "full_review.text_open", "success", context=context, matter=matter,
            object_type="review_run", object_id=run.run_id)
        return templates.TemplateResponse(request=request, name="workbench_text_review.html", context={
            **base_context(request, matter), "matter": matter, "run": run, "coverage": coverage,
            "rows": rows, "sources": sources, "after": after,
            "can_delete_text_review": not override and run.actor_id == actor,
            "can_control_text_review": not override and run.actor_id == actor,
            "next_cursor": rows[-1]["cursor"] if len(rows) == 100 else None,
        }, headers={"Cache-Control": "no-store"})

    @app.post("/matters/{slug}/full-review/{run_id}/text/delete", dependencies=[Depends(require_csrf)])
    def delete_full_text_ledger(request: Request, slug: str, run_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            run = FullTextReviewLedger(bench.workspace).delete(matter.matter_id, context.principal_id, run_id)
        except KeyError as exc:
            raise HTTPException(404, "Text review not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(_query_url(f"/matters/{slug}/full-review", run=run_id, error=str(exc)), status_code=303)
        audit(request, "full_review.text_delete", "success", context=context, matter=matter,
            object_type="review_run", object_id=run_id)
        return RedirectResponse(_query_url(f"/matters/{slug}/full-review", criterion=run.criterion_id), status_code=303)

    @app.get("/matters/{slug}/full-review/{run_id}/text/export", dependencies=[Depends(require_matter_response_lease)])
    def export_full_text_ledger(request: Request, slug: str, run_id: str, format_name: str = Query("json", alias="format", pattern="^(json|csv)$")):
        context = auth_context(request)
        try:
            matter = response_lease_matter(request, slug)
            override = getattr(request.state, "administrator_matter_override", None) == matter.matter_id
            stream = open_text_export(bench.workspace, matter.matter_id, context.principal_id, run_id,
                format_name, administrator_override=override)
        except KeyError as exc:
            raise HTTPException(404, "Text review not found") from exc
        try:
            audit(request, "full_review.text_export", "success", context=context, matter=matter,
                object_type="review_run", object_id=run_id, details={"format": format_name})
            response = stream_text_ledger(stream,
                media_type="application/json" if format_name == "json" else "text/csv",
                release_lease=lambda: bench.finish_matter_response(matter.matter_id, request.state.matter_response_lease["lease_id"]),
                headers={"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="full-text-review.{format_name}"'})
            return transfer_matter_response_lease(request, response)
        except BaseException:
            stream.close()
            raise

    @app.post(
        "/matters/{slug}/full-review/{run_id}/cancel",
        dependencies=[Depends(require_csrf)],
    )
    def cancel_full_review(request: Request, slug: str, run_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            run = bench.workspace.cancel_review_run(
                matter.matter_id, context.principal_id, run_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Review run not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/full-review", run=run_id, error=str(exc)),
                status_code=303,
            )
        audit(
            request, "full_review.cancel", "success", context=context, matter=matter,
            object_type="review_run", object_id=run.run_id,
            details={"state": run.state},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/full-review", criterion=run.criterion_id, run=run.run_id
            ), status_code=303
        )

    @app.post(
        "/matters/{slug}/full-review/{run_id}/retry",
        dependencies=[Depends(require_csrf)],
    )
    def retry_full_review(request: Request, slug: str, run_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            run = bench.workspace.retry_review_run(
                matter.matter_id, context.principal_id, run_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Review run not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/full-review", run=run_id, error=str(exc)),
                status_code=303,
            )
        if bench.full_review is not None:
            bench.full_review.notify()
        audit(
            request, "full_review.retry", "success", context=context, matter=matter,
            object_type="review_run", object_id=run.run_id,
            details={"state": run.state},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/full-review", criterion=run.criterion_id, run=run.run_id
            ), status_code=303
        )

    @app.post(
        "/matters/{slug}/full-review/{run_id}/decisions/{document_id}",
        dependencies=[Depends(require_csrf)],
    )
    def adjudicate_full_review(
        request: Request,
        slug: str,
        run_id: str,
        document_id: str,
        human_decision: str = Form(..., max_length=16),
        note: str = Form("", max_length=2_000),
        expected_updated_at: str = Form("", max_length=64),
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        draft = dict(human_decision=human_decision, human_note=note)
        try:
            run = bench.workspace.review_run(
                matter.matter_id, context.principal_id, run_id
            )
            decision = bench.workspace.adjudicate_review_decision(
                matter.matter_id,
                context.principal_id,
                run_id,
                document_id,
                human_decision=human_decision,
                expected_updated_at=expected_updated_at,
                note=note,
            )
        except KeyError:
            return review_decision_recovery(request, slug, run_id, document_id,
                                            error="Source review unavailable.", draft=draft)
        except WorkspaceProblem as exc:
            return review_decision_recovery(request, slug, run_id, document_id,
                error=str(exc), draft=draft,
                status_code=409 if isinstance(exc, ReviewDecisionConflict) else 400)
        audit(
            request, "full_review.adjudicate", "success", context=context, matter=matter,
            object_type="review_decision", object_id=decision.document_id,
            details={"state": "reviewed"},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/full-review",
                criterion=run.criterion_id,
                run=run.run_id,
                source=decision.document_id,
                notice="Human validation saved",
            ), status_code=303
        )

    @app.get(
        "/matters/{slug}/full-review/{run_id}/export",
        dependencies=[Depends(require_matter_response_lease)],
    )
    def export_full_review_run(
        request: Request,
        slug: str,
        run_id: str,
        format_name: str = Query(
            "csv", alias="format", pattern="^(csv|docx|markdown|json)$"
        ),
    ):
        context = auth_context(request)
        try:
            matter = response_lease_matter(request, slug)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            actor = context.principal_id
            run = bench.workspace.review_run(
                matter.matter_id,
                actor,
                run_id,
                administrator_override=administrator_override,
            )
            criterion = bench.workspace.review_criterion(matter.matter_id, run.criterion_id)
            version = bench.workspace.review_criterion_version(
                matter.matter_id, run.criterion_version_id
            )
            decisions = bench.workspace.review_decisions_for_export(
                matter.matter_id,
                actor,
                run.run_id,
                administrator_override=administrator_override,
            )
            metrics = bench.workspace.review_validation_metrics(
                matter.matter_id,
                actor,
                run.run_id,
                administrator_override=administrator_override,
            )
            with bench.source_store(matter).mutation_guard():
                decisions = bench._hydrate_full_text_export_decisions(matter, run, decisions)
                artifact = export_full_review(
                    matter, criterion, version, run, decisions, metrics, format_name
                )
        except KeyError as exc:
            raise HTTPException(404, "Review run not found") from exc
        except ExportProblem as exc:
            raise HTTPException(409, str(exc)) from exc
        audit(
            request, "full_review.export", "success", context=context, matter=matter,
            object_type="review_run", object_id=run.run_id,
            details={"format": format_name, "count": len(decisions)},
        )
        return download_response(request, artifact)

    @app.post(
        "/matters/{slug}/full-review/{run_id}/report",
        dependencies=[Depends(require_csrf)],
    )
    def full_review_to_report(request: Request, slug: str, run_id: str):
        context = auth_context(request)
        criterion_id = ""
        try:
            matter = authorized_matter(request, slug)
            with bench.source_store(matter).mutation_guard(), bench.workspace._lock:
                run = bench.workspace.review_run(
                    matter.matter_id, context.principal_id, run_id
                )
                criterion_id = run.criterion_id
                if run.state != "succeeded":
                    raise WorkspaceProblem("Wait for this check to finish successfully before saving it to a Report.")
                criterion = bench.workspace.review_criterion(matter.matter_id, criterion_id)
                version = bench.workspace.review_criterion_version(
                    matter.matter_id, run.criterion_version_id
                )
                full_text = FullTextReviewLedger(bench.workspace).enabled(run.run_id)
                decisions = bench.workspace.iter_review_decisions_for_report(
                    matter.matter_id, context.principal_id, run.run_id
                )
                def verified_decisions():
                    for decision in decisions:
                        if full_text:
                            # Validate the complete frozen population, including
                            # uncited decisions and details beyond the Report cap.
                            bench._resolve_full_text_report_support(matter, run, decision, citations=())
                        yield decision
                def reviewer_name(reviewer_id):
                    try:
                        return bench.workspace.get_principal(reviewer_id).display_name
                    except KeyError:
                        return "Not recorded"
                def citation_resolver(decision, selected_locators):
                    return bench._resolve_full_text_report_support(matter, run, decision, citations=selected_locators)
                sections = review_sections(
                    run, verified_decisions(), criterion_title=criterion.title,
                    criterion_version=version.version_number, instructions=version.instructions,
                    ledger_path=_query_url(f"/matters/{matter.slug}/full-review", criterion=run.criterion_id, run=run_id),
                    reviewer_name=reviewer_name,
                    review_mode="full_text" if full_text else "selected_passages",
                    citation_resolver=citation_resolver if full_text else None,
                )
                bench._assert_current_report_section_citations(matter, sections)
                report = bench.workspace.create_report_from_sections(
                    matter.matter_id,
                    context.principal_id,
                    f"Every-source check — {criterion.title}"[:200],
                    f"Criterion version {version.version_number}; frozen population {run.snapshot_count:,} sources.",
                    origin_id=run.run_id,
                    sections=sections,
                )
        except KeyError as exc:
            raise HTTPException(404, "Review run not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/full-review", criterion=criterion_id, run=run_id, error=str(exc)),
                status_code=303,
            )
        audit(
            request, "full_review.report", "success", context=context, matter=matter,
            object_type="report", object_id=report.report_id,
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/reports", report=report.report_id,
                notice="Every-source check summary saved to a new report",
            ), status_code=303
        )

    return research_status_projection

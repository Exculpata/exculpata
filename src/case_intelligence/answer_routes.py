"""Answer routes for the local review workspace."""
from __future__ import annotations

from functools import partial
import re
import uuid
from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from .legacy_names import LEGACY_STEM
from .store_records import WorkspaceProblem
from .workspace_store import WorkspaceStore


def answer_followup(request, matter, message, *, auth_context, lookup, available):
    """Offer an explicit Ask resubmission only from the user's original completed answer."""
    if (message is None or message.role != "assistant" or message.payload.get("answerable") is not False
            or message.payload.get("generator_answerable") is not False
            or message.payload.get("model_called") is not True
            or message.payload.get("kind") != "not-supported" or message.payload.get("workflow") == "research"):
        return None
    actor = auth_context(request).principal_id
    try:
        basis = lookup(
            matter.matter_id, actor, message.conversation_id, message.message_id,
        )
    except KeyError:
        return None
    if basis is None or (message.payload.get("source_scope") and not basis.source_set_id):
        return None
    disabled = not basis.scope_available or not basis.can_query or not available() or basis.has_active_work
    reason = ("The original source scope is unavailable." if not basis.scope_available else
              "Wait for the current review work to finish." if basis.has_active_work else
              "Source preparation and local answering must be ready." if disabled else "")
    key = uuid.uuid5(uuid.NAMESPACE_URL, f"{LEGACY_STEM}:deeper:{matter.matter_id}:{message.message_id}:{actor}").hex
    return dict(question=basis.question, conversation=message.conversation_id, source_set=basis.source_set_id,
        request_key="answer-request-" + key, disabled=disabled, reason=reason,
        has_context=bool(message.payload.get("recorded_context_job") or message.payload.get("notebook_context")))


def install_answer_routes(
    app, *, MAX_QUESTION_CHARS, _query_url, _source_review_return_href, answer_projection, audit,
    auth_context, authorized_matter, base_context, bench, refresh_context_authority, require_csrf,
    research_status_projection, templates,
):
    templates.env.globals["answer_followup"] = partial(
        answer_followup, auth_context=auth_context, lookup=bench.workspace.answer_investigation_basis,
        available=lambda: bench.generator.available,
    )

    @app.get('/matters/{slug}/answer-jobs/{job_id}/context')
    def answer_context_receipt(request: Request, slug: str, job_id: str, format_name: str = Query("html", alias="format", pattern="^(html|json)$")):
        from .answer_context_repository import AnswerContextRepository
        from .matter_context import MatterContextService
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            administrator_override = getattr(request.state, 'administrator_matter_override', None) == matter.matter_id
            read_actor = matter.owner_id if administrator_override else context.principal_id
            with bench.source_store(matter).mutation_guard(), bench.workspace._lock:
                bench.workspace._check_answer_conversation_locked(matter.matter_id, job_id)
                receipt = AnswerContextRepository(bench.workspace).receipt(matter.matter_id, job_id)
                if receipt is None:
                    raise KeyError(job_id)
                service = MatterContextService(bench.assertion_service(matter))
                budget = service.budget()
                receipt['current_state'] = [dict(kind=row['entry']['kind'], object_id=row['entry']['object_id'],
                    state=service._row(matter.matter_id, read_actor, row['entry'], budget)['state'])
                    for row in receipt['snapshot']['records']]
                receipt['selection_now'] = service.repository.selection(matter.matter_id, receipt['snapshot']['actor_id'])['revision']
                from .answer_context import references
                refs = references(receipt['snapshot'])
                indexes = service.entities.validate_references(refs)
                available = {refs[i]['support_token'] for i in indexes}
                response = (JSONResponse(receipt, headers={'Cache-Control': 'no-store'}) if format_name == 'json' else
                    templates.TemplateResponse(request=request, name='workbench_answer_context.html',
                        context={**base_context(request, matter), 'matter': matter, 'receipt': receipt,
                                 'available_support_tokens': available}, headers={'Cache-Control':'no-store'}))
                refresh_context_authority(request, slug, context, administrator_override)
                return response
        except KeyError as exc:
            raise HTTPException(404, 'Answer context is unavailable') from exc

    @app.post(
        "/matters/{slug}/ask",
        dependencies=[Depends(require_csrf)],
    )
    def ask_question(
        request: Request,
        slug: str,
        question: str = Form(..., max_length=MAX_QUESTION_CHARS),
        conversation: str = Form("", max_length=80),
        request_key: str = Form("", max_length=47),
        source_set: str = Form("", max_length=80),
        notebook_mode: str = Form("", max_length=24),
        notebook_item: list[str] = Form(default=[]),
        use_saved_context: bool = Form(False),
        expected_selection_revision: int | None = Form(None),
        review_task: str = Form("answer", pattern="^(answer|research)$"),
    ):
        wants_json = "application/json" in request.headers.get("accept", "")
        context = auth_context(request)
        origin = _source_review_return_href(slug, request.query_params.get("entity_return_to", ""))
        try:
            matter = authorized_matter(request, slug)
            if use_saved_context and (notebook_mode or notebook_item or review_task != 'answer'):
                raise WorkspaceProblem('Saved context is available only for focused answers and cannot be combined with another context mode.')
            if notebook_item and notebook_mode not in ('', 'selected'):
                raise WorkspaceProblem('Choose one legacy notebook context mode.')
            if source_set:
                try:
                    bench.workspace.source_set(matter.matter_id, source_set)
                except KeyError as exc:
                    raise WorkspaceProblem(
                        "That source set is empty or no longer available."
                    ) from exc
            readiness = bench.workspace.matter_readiness(matter.matter_id)
            if not readiness.can_query:
                if readiness.state == "empty":
                    message = "Add at least one source before asking a question."
                elif readiness.state == "preparing":
                    message = (
                        "Matter preparation is still active. Wait for uploading, OCR, "
                        "transcription and source preparation to finish, then send this question."
                    )
                else:
                    message = (
                        "No source is searchable yet. Retry or remove an affected "
                        "source, then send this question."
                    )
                raise WorkspaceProblem(message)
            active = (
                bench.workspace.get_conversation(matter.matter_id, conversation)
                if conversation.strip()
                else None
            )
            key = request_key or f"answer-request-{uuid.uuid4().hex}"
            if review_task == "research":
                if not bench.generator.available:
                    raise WorkspaceProblem(
                        "Broader investigation is unavailable while local answering is offline."
                    )
                research_conversation = active or bench.workspace.get_conversation(
                    matter.matter_id
                )
                match = re.fullmatch(r"answer-request-([0-9a-f]{32})", key)
                research_key = (
                    f"research-request-{match.group(1)}"
                    if match
                    else f"research-request-{uuid.uuid4().hex}"
                )
                research_title = WorkspaceStore._automatic_conversation_title(
                    question, maximum=120
                )
                research, created = bench.workspace.queue_research_job(
                    matter.matter_id,
                    context.principal_id,
                    question,
                    research_title,
                    research_key,
                    source_set or None,
                    conversation_id=research_conversation.conversation_id,
                )
                if bench.research is not None:
                    bench.research.notify()
                audit(
                    request,
                    "research.create",
                    "success",
                    context=context,
                    matter=matter,
                    object_type="research_job",
                    object_id=research.job_id,
                    details={"created": created, "state": research.state},
                )
                workspace_url = _query_url(
                    f"/matters/{slug}",
                    conversation=research_conversation.conversation_id,
                    notice="Broader investigation saved in this conversation",
                    entity_return_to=origin,
                )
                if wants_json:
                    return JSONResponse(
                        {
                            **research_status_projection(matter, research, origin=origin),
                            "workspace_url": workspace_url,
                        },
                        status_code=202 if created else 200,
                    )
                return RedirectResponse(workspace_url, status_code=303)
            if active is not None and any(
                item.conversation_id == active.conversation_id
                and item.state in {"queued", "running"}
                for item in bench.workspace.research_jobs(
                    matter.matter_id, context.principal_id
                )
            ):
                raise WorkspaceProblem(
                    "A broader investigation is still working in this conversation. "
                    "Wait for it to return before asking a follow-up."
                )
            selected_notebook_items = tuple(
                item_id for item_id in notebook_item if item_id.strip()
            )
            selected_notebook_mode = (
                "selected" if selected_notebook_items else notebook_mode or None
            )
            job, created = bench.queue_answer(
                matter,
                active,
                question,
                key,
                context.principal_id,
                source_set or None,
                selected_notebook_mode,
                selected_notebook_items,
                use_saved_context=use_saved_context,
                expected_selection_revision=expected_selection_revision,
                check_authority=lambda: refresh_context_authority(request, slug, context, False),
            )
            projected = answer_projection(request, matter, job)
            if active is None and created:
                audit(
                    request,
                    "conversation.create",
                    "success",
                    context=context,
                    matter=matter,
                    object_type="conversation",
                    object_id=job.conversation_id,
                    details={"state": "active"},
                )
            audit(
                request,
                "answer.submit",
                "success",
                context=context,
                matter=matter,
                object_type="answer_job",
                object_id=job.job_id,
                details={
                    "created": created,
                    "state": job.state,
                    "count": len(selected_notebook_items),
                },
            )
            if wants_json:
                return JSONResponse(projected, status_code=202 if created else 200)
            return RedirectResponse(projected["workspace_url"], status_code=303)
        except KeyError as exc:
            raise HTTPException(404, "Matter or conversation not found") from exc
        except WorkspaceProblem as exc:
            if wants_json:
                return JSONResponse({"message": str(exc)}, status_code=409)
            return RedirectResponse(
                _query_url(f"/matters/{slug}", conversation=conversation, error=str(exc), entity_return_to=origin),
                status_code=303,
            )

    @app.get("/matters/{slug}/answer-jobs/{job_id}")
    def answer_job_status(request: Request, slug: str, job_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            job = bench.workspace.get_answer_job(
                matter.matter_id, context.principal_id, job_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Answer request not found") from exc
        return answer_projection(request, matter, job)

    @app.get("/matters/{slug}/answer-jobs/{job_id}/result")
    def answer_job_result(request: Request, slug: str, job_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            job = bench.workspace.get_answer_job(
                matter.matter_id, context.principal_id, job_id
            )
            projected = answer_projection(request, matter, job)
        except KeyError as exc:
            raise HTTPException(404, "Answer request not found") from exc
        if job.state != "succeeded":
            return JSONResponse(
                {
                    "message": "This answer is not ready yet.",
                    "state": job.state,
                    "status_url": projected["status_url"],
                },
                status_code=409,
                headers={"Cache-Control": "no-store"},
            )
        return RedirectResponse(
            projected["workspace_url"],
            status_code=303,
            headers={"Cache-Control": "no-store"},
        )

    @app.post(
        "/matters/{slug}/answer-jobs/{job_id}/cancel",
        dependencies=[Depends(require_csrf)],
    )
    def cancel_answer_job(request: Request, slug: str, job_id: str):
        wants_json = "application/json" in request.headers.get("accept", "")
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            job = bench.workspace.cancel_answer_job(
                matter.matter_id, context.principal_id, job_id
            )
            projected = answer_projection(request, matter, job)
        except KeyError as exc:
            raise HTTPException(404, "Answer request not found") from exc
        except WorkspaceProblem as exc:
            if wants_json:
                return JSONResponse({"message": str(exc)}, status_code=409)
            return RedirectResponse(
                _query_url(f"/matters/{slug}", error=str(exc)), status_code=303
            )
        audit(
            request,
            "answer.cancel",
            "success",
            context=context,
            matter=matter,
            object_type="answer_job",
            object_id=job.job_id,
            details={"state": job.state},
        )
        if wants_json:
            return JSONResponse(projected)
        return RedirectResponse(projected["workspace_url"], status_code=303)
    @app.post(
        "/matters/{slug}/answer-jobs/{job_id}/retry",
        dependencies=[Depends(require_csrf)],
    )
    def retry_answer_job(request: Request, slug: str, job_id: str):
        wants_json = "application/json" in request.headers.get("accept", "")
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            readiness = bench.workspace.matter_readiness(matter.matter_id)
            if not readiness.can_query:
                if readiness.state == "preparing":
                    raise WorkspaceProblem(
                        "Matter preparation is active. Wait for uploading, OCR, "
                        "transcription and source preparation to finish, then retry this answer."
                    )
                raise WorkspaceProblem(
                    "No source is searchable yet. Retry or remove an affected "
                    "source before retrying this answer."
                )
            job = bench.workspace.retry_answer_job(
                matter.matter_id, context.principal_id, job_id
            )
            if bench.answers is not None:
                bench.answers.notify()
            projected = answer_projection(request, matter, job)
        except KeyError as exc:
            raise HTTPException(404, "Answer request not found") from exc
        except WorkspaceProblem as exc:
            if wants_json:
                return JSONResponse({"message": str(exc)}, status_code=409)
            return RedirectResponse(
                _query_url(f"/matters/{slug}", error=str(exc)), status_code=303
            )
        audit(
            request,
            "answer.retry",
            "success",
            context=context,
            matter=matter,
            object_type="answer_job",
            object_id=job.job_id,
            details={"state": job.state},
        )
        if wants_json:
            return JSONResponse(projected)
        return RedirectResponse(projected["workspace_url"], status_code=303)

    return ask_question

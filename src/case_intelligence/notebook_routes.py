"""Notebook routes for the local review workspace."""
from __future__ import annotations

import re
import uuid
from typing import Mapping
from urllib.parse import parse_qs, urlencode, urlparse
from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from .answer_question_drafts import register_answer_question_routes
from .store import NOTEBOOK_STATUSES, NOTEBOOK_TYPES
from .store_records import WorkspaceProblem, NotebookEditConflict
from .export_contracts import ExportProblem
from .conversation_exports import export_answer, export_conversation
from .work_product_exports import export_notebook


def install_notebook_routes(
    app, *, _query_url, _source_review_return_href, audit, auth_context, authorized_matter,
    base_context, bench, download_response, notebook_export_entries, refresh_context_authority,
    require_csrf, require_matter_response_lease, response_lease_matter, templates,
    transfer_matter_response_lease,
):
    @app.post(
        "/matters/{slug}/notebook/items",
        dependencies=[Depends(require_csrf)],
    )
    def create_notebook_item(
        request: Request,
        slug: str,
        item_type: str = Form("note", max_length=24),
        status: str = Form("needs_review", max_length=24),
        title: str = Form(..., max_length=160),
        body: str = Form("", max_length=20_000),
        date_label: str = Form("", max_length=100),
        pinned: str = Form("", max_length=8),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            item, _created = bench.workspace.create_notebook_item(
                matter.matter_id,
                context.principal_id,
                item_type=item_type,
                status=status,
                title=title,
                body=body,
                date_label=date_label,
                pinned=pinned == "yes",
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/notebook", error=str(exc)),
                status_code=303,
            )
        audit(
            request,
            "notebook.item_create",
            "success",
            context=context,
            matter=matter,
            object_type="notebook_item",
            object_id=item.item_id,
            details={"state": item.status},
        )
        return RedirectResponse(
            _query_url(f"/matters/{slug}/notebook", notice="Notebook item saved")
            + f"#{item.item_id}",
            status_code=303,
        )

    def notebook_edit_recovery(
        request: Request, slug: str, item_id: str, *, error: str,
        draft: Mapping[str, object] | None = None, status_code: int = 409,
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        try:
            current = bench.workspace.notebook_item(matter.matter_id, context.principal_id, item_id)
            references = bench.workspace.notebook_references(matter.matter_id, context.principal_id, item_id)
        except KeyError:
            # Recheck matter authority before retaining the submitted draft for
            # a deleted note. Never recreate a deleted item or its source links.
            matter = authorized_matter(request, slug)
            current, references = None, ()
            error = "This case note was deleted. Your unsaved text is below." if draft else "This case note is no longer available."
        return templates.TemplateResponse(
            request=request, name="workbench_notebook_edit_recovery.html",
            context={
                **base_context(request, matter), "matter": matter,
                "current_item": current, "edit_item": draft,
                "edit_revision": current.updated_at if current else "",
                "can_save": current is not None, "error": error,
                "notebook_types": NOTEBOOK_TYPES, "notebook_statuses": NOTEBOOK_STATUSES,
                "references": references,
                "available_support_tokens": bench.available_notebook_support_tokens(matter, references),
            },
            status_code=status_code, headers={"Cache-Control": "no-store"},
        )

    @app.post(
        "/matters/{slug}/notebook/items/{item_id}",
        dependencies=[Depends(require_csrf)],
    )
    def update_notebook_item(
        request: Request,
        slug: str,
        item_id: str,
        item_type: str = Form(..., max_length=24),
        status: str = Form(..., max_length=24),
        title: str = Form(..., max_length=160),
        body: str = Form("", max_length=20_000),
        date_label: str = Form("", max_length=100),
        pinned: str = Form("", max_length=8),
        expected_updated_at: str = Form("", max_length=64),
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        draft = dict(item_id=item_id, item_type=item_type, status=status, title=title,
                     body=body, date_label=date_label, is_pinned=pinned == "yes")
        try:
            item = bench.workspace.update_notebook_item(
                matter.matter_id,
                context.principal_id,
                item_id,
                item_type=item_type,
                status=status,
                title=title,
                body=body,
                date_label=date_label,
                pinned=pinned == "yes",
                expected_updated_at=expected_updated_at,
            )
        except KeyError:
            return notebook_edit_recovery(request, slug, item_id, error="Case note unavailable.", draft=draft)
        except WorkspaceProblem as exc:
            return notebook_edit_recovery(
                request, slug, item_id, error=str(exc), draft=draft,
                status_code=409 if isinstance(exc, NotebookEditConflict) else 400,
            )
        audit(
            request,
            "notebook.item_update",
            "success",
            context=context,
            matter=matter,
            object_type="notebook_item",
            object_id=item.item_id,
            details={"state": item.status},
        )
        return RedirectResponse(
            _query_url(f"/matters/{slug}/notebook", notice="Notebook item updated")
            + f"#{item.item_id}",
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/notebook/items/{item_id}/status",
        dependencies=[Depends(require_csrf)],
    )
    def update_notebook_item_status(
        request: Request,
        slug: str,
        item_id: str,
        status: str = Form(..., max_length=24),
        expected_updated_at: str = Form("", max_length=64),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            item = bench.workspace.set_notebook_item_status(
                matter.matter_id, context.principal_id, item_id, status,
                expected_updated_at=expected_updated_at
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter notebook item not found") from exc
        except WorkspaceProblem as exc:
            return notebook_edit_recovery(
                request, slug, item_id, error=str(exc),
                status_code=409 if isinstance(exc, NotebookEditConflict) else 400,
            )
        audit(
            request,
            "notebook.item_review",
            "success",
            context=context,
            matter=matter,
            object_type="notebook_item",
            object_id=item.item_id,
            details={"state": item.status},
        )
        return RedirectResponse(
            _query_url(f"/matters/{slug}/notebook", notice="Review status updated")
            + f"#{item.item_id}",
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/notebook/items/{item_id}/delete",
        dependencies=[Depends(require_csrf)],
    )
    def delete_notebook_item(
        request: Request, slug: str, item_id: str,
        expected_updated_at: str = Form("", max_length=64),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            item = bench.workspace.delete_notebook_item(
                matter.matter_id, context.principal_id, item_id,
                expected_updated_at=expected_updated_at
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter notebook item not found") from exc
        except WorkspaceProblem as exc:
            return notebook_edit_recovery(request, slug, item_id, error=str(exc))
        audit(
            request,
            "notebook.item_delete",
            "success",
            context=context,
            matter=matter,
            object_type="notebook_item",
            object_id=item.item_id,
            details={"state": "deleted"},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/notebook", notice="Notebook item permanently deleted"
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/notebook/suggestions",
        dependencies=[Depends(require_csrf)],
    )
    def find_notebook_suggestions(
        request: Request,
        slug: str,
        source_set: str = Form("", max_length=80),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            result = bench.suggest_notebook_references(
                matter,
                context.principal_id,
                source_set_id=source_set or None,
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter or source set not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/notebook", error=str(exc)),
                status_code=303,
            )
        audit(
            request,
            "notebook.suggest",
            "success",
            context=context,
            matter=matter,
            object_type="notebook",
            object_id=matter.matter_id,
            details={"count": int(result["created"]), "state": "suggested"},
        )
        notice_value = (
            f"Added {result['created']} new review suggestion(s) from "
            f"{result['scanned_units']} source section(s)"
        )
        if result["capped"]:
            notice_value += "; this bounded pass can be run again after review"
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/notebook", status="suggested", notice=notice_value
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/notebook/from-support/{token}",
        dependencies=[Depends(require_csrf)],
    )
    def save_support_notebook(request: Request, slug: str, token: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            item, created = bench.save_support_to_notebook(
                matter, context.principal_id, token
            )
        except KeyError as exc:
            raise HTTPException(404, "Supporting source is unavailable") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}", support=token,
                           error=f"{exc} The source remains available; review it before trying another save."),
                status_code=303,
            )
        audit(
            request,
            "notebook.capture_citation",
            "success",
            context=context,
            matter=matter,
            object_type="notebook_item",
            object_id=item.item_id,
            details={"created": created, "state": item.status},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/notebook",
                notice="Citation saved to the notebook" if created else "Citation was already in the notebook",
            )
            + f"#{item.item_id}",
            status_code=303,
        )

    @app.get("/matters/{slug}/conversations/{conversation_id}/messages/{message_id}/cited-context/{passage}/{citation_index}",
             dependencies=[Depends(require_matter_response_lease)])
    def answer_cited_context(
        request: Request, slug: str, conversation_id: str, message_id: str,
        passage: str, citation_index: int,
        format_name: str = Query("html", alias="format", pattern="^(html|json)$"),
    ):
        from .answer_cited_context import saved_cited_context

        context = auth_context(request)
        matter = response_lease_matter(request, slug)
        administrator_override = getattr(request.state, "administrator_matter_override", None) == matter.matter_id
        with bench.source_store(matter).mutation_guard(), bench.workspace._lock:
            refresh_context_authority(request, slug, context, administrator_override)
            try:
                comparison = saved_cited_context(bench, matter, conversation_id,
                    message_id, passage, citation_index)
            except KeyError as exc:
                raise HTTPException(404, "Saved answer citation not found") from exc
            if format_name == "json":
                response = JSONResponse(comparison, headers={"Cache-Control": "no-store"})
            else:
                response = templates.TemplateResponse(request=request,
                    name="workbench_cited_context.html", context={
                        **base_context(request, matter, include_assistant=False), "matter": matter,
                        "comparison": comparison,
                        "answer_href": (_query_url(f"/matters/{slug}", conversation=conversation_id)
                            + f"#answer-support-{message_id}"),
                    }, headers={"Cache-Control": "no-store"})
            # HTML navigation also uses the original administrator role, even
            # when target-matter access was granted through ordinary membership.
            refresh_context_authority(request, slug, context, administrator_override,
                require_administrator=format_name == "html" and context.is_administrator)
            return transfer_matter_response_lease(request, response)

    @app.post(
        "/matters/{slug}/conversations/{conversation_id}/messages/{message_id}/notebook/claims/{claim_index}",
        dependencies=[Depends(require_csrf)],
    )
    def save_answer_claim_notebook(
        request: Request,
        slug: str,
        conversation_id: str,
        message_id: str,
        claim_index: int,
        return_to: str = Form("", max_length=4000),
    ):
        context = auth_context(request)
        wants_json = "application/json" in request.headers.get("accept", "")
        return_path = _source_review_return_href(slug, return_to)

        def return_with_feedback(message: str, *, error: bool = False):
            fallback = _query_url(f"/matters/{slug}", conversation=conversation_id)
            if not error:
                fallback += "#latest"
            parsed = urlparse(return_path or fallback)
            query = parse_qs(parsed.query, keep_blank_values=True)
            query.pop("error", None)
            query.pop("notice", None)
            query["error" if error else "notice"] = [message]
            return RedirectResponse(parsed._replace(query=urlencode(query, doseq=True)).geturl(), status_code=303)
        try:
            matter = authorized_matter(request, slug)
            item, created = bench.save_answer_to_notebook(
                matter,
                context.principal_id,
                conversation_id,
                message_id,
                claim_index,
            )
        except KeyError as exc:
            raise HTTPException(404, "Saved answer passage not found") from exc
        except WorkspaceProblem as exc:
            if wants_json:
                return JSONResponse({"message": str(exc)}, status_code=409,
                                    headers={"Cache-Control": "no-store"})
            return return_with_feedback(str(exc), error=True)
        audit(
            request,
            "notebook.capture_answer",
            "success",
            context=context,
            matter=matter,
            object_type="notebook_item",
            object_id=item.item_id,
            details={"created": created, "state": item.status},
        )
        notice = ("Passage saved to case notes for review." if created
                  else "That passage was already saved to case notes.")
        if wants_json:
            return JSONResponse({"message": notice, "created": created,
                                 "item_id": item.item_id, "status": item.status},
                                headers={"Cache-Control": "no-store"})
        return return_with_feedback(notice)

    def _answer_feedback(slug: str, conversation_id: str, return_path: str | None, message: str, *, error: bool = False):
        fallback = _query_url(f"/matters/{slug}", conversation=conversation_id)
        if not error:
            fallback += "#latest"
        parsed = urlparse(return_path or fallback)
        query = parse_qs(parsed.query, keep_blank_values=True)
        query.pop("error", None)
        query.pop("notice", None)
        query["error" if error else "notice"] = [message]
        return RedirectResponse(parsed._replace(query=urlencode(query, doseq=True)).geturl(), status_code=303)

    suggestion_kind_labels = {"person": "Person", "organization": "Organization", "thing": "Thing",
                              "identifier": "Identifier", "date": "Date"}

    @app.post(
        "/matters/{slug}/conversations/{conversation_id}/messages/{message_id}/suggestions/claims/{claim_index}/preview",
        dependencies=[Depends(require_csrf)],
    )
    def preview_answer_claim_suggestions(
        request: Request,
        slug: str,
        conversation_id: str,
        message_id: str,
        claim_index: int,
        return_to: str = Form("", max_length=4000),
    ):
        context = auth_context(request)
        wants_json = "application/json" in request.headers.get("accept", "")
        return_path = _source_review_return_href(slug, return_to)
        try:
            matter = authorized_matter(request, slug)
            preview = bench.preview_answer_claim_suggestions(
                matter, context.principal_id, conversation_id, message_id, claim_index)
        except KeyError as exc:
            raise HTTPException(404, "Saved answer passage not found") from exc
        except WorkspaceProblem as exc:
            if wants_json:
                return JSONResponse({"message": str(exc)}, status_code=409, headers={"Cache-Control": "no-store"})
            return _answer_feedback(slug, conversation_id, return_path, str(exc), error=True)
        items = [{**item, "kind_label": suggestion_kind_labels.get(item["kind"], item["kind"].title())}
                 for item in preview["items"]]
        count = sum(item["count"] for item in items)
        if count:
            message = f"{count} new suggestion{'' if count == 1 else 's'} found. Nothing is added until you choose Add."
        else:
            message = "No new people, things or dates: they are already suggested, or none were found."
        if preview["failed"]:
            message += " Some passages could not be read; try again."
        save_url = (f"/matters/{slug}/conversations/{conversation_id}/messages/{message_id}"
                    f"/suggestions/claims/{claim_index}")
        if wants_json:
            return JSONResponse({"message": message, "items": items, "count": count,
                                 "passages": preview["passages"], "basis": preview["basis"],
                                 "save_url": save_url}, headers={"Cache-Control": "no-store"})
        if not count:
            return _answer_feedback(slug, conversation_id, return_path, message)
        response = templates.TemplateResponse(
            request=request,
            name="workbench_suggestion_preview.html",
            context={**base_context(request, matter), "matter": matter, "items": items, "message": message,
                     "count": count, "passages": preview["passages"],
                     "basis": preview["basis"], "save_url": save_url, "return_to": return_path or "",
                     "back_url": return_path or _query_url(f"/matters/{slug}", conversation=conversation_id) + "#latest"},
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post(
        "/matters/{slug}/conversations/{conversation_id}/messages/{message_id}/suggestions/claims/{claim_index}",
        dependencies=[Depends(require_csrf)],
    )
    def suggest_from_answer_claim(
        request: Request,
        slug: str,
        conversation_id: str,
        message_id: str,
        claim_index: int,
        basis: str = Form("", max_length=64),
        return_to: str = Form("", max_length=4000),
    ):
        context = auth_context(request)
        wants_json = "application/json" in request.headers.get("accept", "")
        return_path = _source_review_return_href(slug, return_to)
        try:
            if not re.fullmatch(r"[0-9a-f]{64}", basis):
                raise WorkspaceProblem("Review the suggestions before adding them.")
            matter = authorized_matter(request, slug)

            def record(added: int, passages: int) -> None:
                # Inside the suggestion transaction (same connection, re-entrant
                # lock), so the audit event commits or rolls back with the writes.
                bench.workspace._append_audit_event_locked(
                    actor_principal_id=context.principal_id,
                    session_id=context.session.session_id if context.session is not None else None,
                    matter_id=matter.matter_id,
                    request_id=getattr(request.state, "request_id", f"request-{uuid.uuid4().hex}"),
                    action="entity.suggest_from_answer", outcome="success",
                    object_type="message", object_id=message_id,
                    details={"count": int(added), "unit_count": int(passages), "state": "suggested"})
            result = bench.suggest_from_answer_claim(
                matter, context.principal_id, conversation_id, message_id, claim_index, basis, record=record)
        except KeyError as exc:
            raise HTTPException(404, "Saved answer passage not found") from exc
        except WorkspaceProblem as exc:
            if wants_json:
                return JSONResponse({"message": str(exc)}, status_code=409,
                                    headers={"Cache-Control": "no-store"})
            return _answer_feedback(slug, conversation_id, return_path, str(exc), error=True)
        added, dates = int(result["added"]), int(result["dates"])
        if added:
            notice = f"Added {added} suggestion{'' if added == 1 else 's'} for review"
            if dates:
                notice += f", including {dates} date{'' if dates == 1 else 's'}"
            notice += "."
        else:
            notice = "No new people, things or dates: they are already suggested, or none were found."
        if result["failed"]:
            notice += " Some passages could not be read; try again."
        if wants_json:
            return JSONResponse({
                "message": notice, "added": added, "dates": dates,
                "inbox_url": f"/matters/{slug}/entities#suggestions",
                "timeline_url": f"/matters/{slug}/chronology#found-dates-heading" if dates else "",
            }, headers={"Cache-Control": "no-store"})
        return _answer_feedback(slug, conversation_id, return_path, notice)

    register_answer_question_routes(
        app, bench=bench, templates=templates, auth_context=auth_context, base_context=base_context,
        require_csrf=require_csrf, authorized_matter=authorized_matter, audit=audit, answer_feedback=_answer_feedback, query_url=_query_url, review_return_href=_source_review_return_href)

    @app.post(
        "/matters/{slug}/conversations/{conversation_id}/messages/{message_id}/notebook/claims/{claim_index}/citations/{citation_index}",
        dependencies=[Depends(require_csrf)],
    )
    def save_answer_citation_notebook(
        request: Request,
        slug: str,
        conversation_id: str,
        message_id: str,
        claim_index: int,
        citation_index: int,
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            item, created = bench.save_answer_to_notebook(
                matter,
                context.principal_id,
                conversation_id,
                message_id,
                claim_index,
                citation_index=citation_index,
            )
        except KeyError as exc:
            raise HTTPException(404, "Saved answer citation not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(
                    f"/matters/{slug}", conversation=conversation_id, error=str(exc)
                ),
                status_code=303,
            )
        audit(
            request,
            "notebook.capture_citation",
            "success",
            context=context,
            matter=matter,
            object_type="notebook_item",
            object_id=item.item_id,
            details={"created": created, "state": item.status},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}",
                conversation=conversation_id,
                notice="Citation saved to the notebook" if created else "That citation was already saved",
            )
            + "#latest",
            status_code=303,
        )

    @app.get(
        "/matters/{slug}/notebook/export",
        dependencies=[Depends(require_matter_response_lease)],
    )
    def download_notebook(
        request: Request,
        slug: str,
        format_name: str = Query("docx", alias="format", pattern="^(docx|markdown|csv)$"),
    ):
        context = auth_context(request)
        try:
            matter = response_lease_matter(request, slug)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            entries = notebook_export_entries(
                matter,
                context.principal_id,
                administrator_override=administrator_override,
            )
            artifact = export_notebook(matter, entries, format_name)
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        except ExportProblem as exc:
            return PlainTextResponse(str(exc), status_code=409)
        audit(
            request,
            "work_product.export",
            "success",
            context=context,
            matter=matter,
            object_type="notebook",
            object_id=matter.matter_id,
            details={"kind": "notebook", "format": format_name},
        )
        return download_response(request, artifact)

    @app.get(
        "/matters/{slug}/notebook/items/{item_id}/export",
        dependencies=[Depends(require_matter_response_lease)],
    )
    def download_notebook_item(
        request: Request,
        slug: str,
        item_id: str,
        format_name: str = Query("docx", alias="format", pattern="^(docx|markdown)$"),
    ):
        context = auth_context(request)
        try:
            matter = response_lease_matter(request, slug)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            entries = notebook_export_entries(
                matter,
                context.principal_id,
                item_id=item_id,
                administrator_override=administrator_override,
            )
            artifact = export_notebook(
                matter,
                entries,
                format_name,
                heading=entries[0][0].title,
                stem=f"{matter.display_name}-{entries[0][0].title}",
            )
        except (KeyError, IndexError) as exc:
            raise HTTPException(404, "Matter notebook item not found") from exc
        except ExportProblem as exc:
            return PlainTextResponse(str(exc), status_code=409)
        audit(
            request,
            "work_product.export",
            "success",
            context=context,
            matter=matter,
            object_type="notebook_item",
            object_id=item_id,
            details={"kind": "notebook_item", "format": format_name},
        )
        return download_response(request, artifact)

    @app.get(
        "/matters/{slug}/conversations/{conversation_id}/export",
        dependencies=[Depends(require_matter_response_lease)],
    )
    def download_conversation(
        request: Request,
        slug: str,
        conversation_id: str,
        format_name: str = Query("docx", alias="format", pattern="^(docx|markdown)$"),
    ):
        try:
            matter = response_lease_matter(request, slug)
            conversation = bench.workspace.get_conversation_any(
                matter.matter_id, conversation_id
            )
            messages = bench.workspace.messages(matter.matter_id, conversation_id)
            artifact = export_conversation(
                matter, conversation, messages, format_name,
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter or conversation not found") from exc
        except ExportProblem as exc:
            return PlainTextResponse(str(exc), status_code=409)
        audit(
            request,
            "work_product.export",
            "success",
            matter=matter,
            object_type="conversation",
            object_id=conversation.conversation_id,
            details={"kind": "conversation", "format": format_name},
        )
        return download_response(request, artifact)

    @app.get(
        "/matters/{slug}/conversations/{conversation_id}/messages/{message_id}/export",
        dependencies=[Depends(require_matter_response_lease)],
    )
    def download_answer(
        request: Request,
        slug: str,
        conversation_id: str,
        message_id: str,
        format_name: str = Query("docx", alias="format", pattern="^(docx|markdown)$"),
    ):
        try:
            matter = response_lease_matter(request, slug)
            conversation = bench.workspace.get_conversation_any(
                matter.matter_id, conversation_id
            )
            messages = bench.workspace.messages(matter.matter_id, conversation_id)
            answer_index = next(
                index
                for index, message in enumerate(messages)
                if message.message_id == message_id and message.role == "assistant"
            )
            answer = messages[answer_index]
            question = next(
                (
                    message
                    for message in reversed(messages[:answer_index])
                    if message.role == "user"
                ),
                None,
            )
            artifact = export_answer(
                matter, conversation, answer, question, format_name,
            )
        except (KeyError, StopIteration) as exc:
            raise HTTPException(404, "Saved answer not found") from exc
        except ExportProblem as exc:
            return PlainTextResponse(str(exc), status_code=409)
        audit(
            request,
            "work_product.export",
            "success",
            matter=matter,
            object_type="message",
            object_id=answer.message_id,
            details={"kind": "answer", "format": format_name},
        )
        return download_response(request, artifact)

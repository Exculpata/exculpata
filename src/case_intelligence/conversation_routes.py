"""Conversation routes for the local review workspace."""
from __future__ import annotations

from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from .store_records import SharedEditConflict
from .workspace_store import WorkspaceProblem


def install_conversation_routes(
    app, *, _query_url, audit, auth_context, authorized_matter, base_context, bench, require_csrf,
    templates,
):
    @app.post(
        "/matters/{slug}/conversations",
        dependencies=[Depends(require_csrf)],
    )
    def new_conversation(request: Request, slug: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            conversation = bench.workspace.create_conversation(
                matter.matter_id,
                actor_id=context.principal_id,
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        audit(
            request,
            "conversation.create",
            "success",
            matter=matter,
            object_type="conversation",
            object_id=conversation.conversation_id,
        )
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse(
                {
                    "conversation_id": conversation.conversation_id,
                    "title": conversation.title,
                    "updated_at": conversation.updated_at,
                    "fragment_url": _query_url(
                        f"/matters/{slug}/assistant",
                        conversation=conversation.conversation_id,
                    ),
                    "open_url": _query_url(
                        f"/matters/{slug}",
                        conversation=conversation.conversation_id,
                    )
                    + "#evidence-conversation",
                },
                status_code=201,
            )
        return RedirectResponse(
            _query_url(f"/matters/{slug}", conversation=conversation.conversation_id),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/conversations/{conversation_id}/rename",
        dependencies=[Depends(require_csrf)],
    )
    def rename_conversation(
        request: Request,
        slug: str,
        conversation_id: str,
        title: str = Form(..., max_length=120),
        expected_updated_at: str = Form(..., max_length=64),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            conversation = bench.workspace.rename_conversation(
                matter.matter_id, conversation_id, title, actor_id=context.principal_id,
                expected_updated_at=expected_updated_at,
            )
        except SharedEditConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, "Matter or conversation not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(
                    f"/matters/{slug}",
                    conversation=conversation_id,
                    error=str(exc),
                ),
                status_code=303,
            )
        audit(
            request,
            "conversation.rename",
            "success",
            matter=matter,
            object_type="conversation",
            object_id=conversation.conversation_id,
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}",
                conversation=conversation.conversation_id,
                notice="Conversation renamed",
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/conversations/{conversation_id}/pin",
        dependencies=[Depends(require_csrf)],
    )
    def pin_conversation(request: Request, slug: str, conversation_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            conversation = bench.workspace.set_conversation_pinned(
                matter.matter_id,
                conversation_id,
                context.principal_id,
                True,
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter or conversation not found") from exc
        audit(
            request,
            "conversation.pin",
            "success",
            context=context,
            matter=matter,
            object_type="conversation",
            object_id=conversation.conversation_id,
            details={"state": "active"},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}",
                conversation=conversation.conversation_id,
                notice="Conversation pinned",
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/conversations/{conversation_id}/unpin",
        dependencies=[Depends(require_csrf)],
    )
    def unpin_conversation(request: Request, slug: str, conversation_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            conversation = bench.workspace.set_conversation_pinned(
                matter.matter_id,
                conversation_id,
                context.principal_id,
                False,
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter or conversation not found") from exc
        audit(
            request,
            "conversation.unpin",
            "success",
            context=context,
            matter=matter,
            object_type="conversation",
            object_id=conversation.conversation_id,
            details={"state": "active"},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}",
                conversation=conversation.conversation_id,
                notice="Conversation unpinned",
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/conversations/{conversation_id}/archive",
        dependencies=[Depends(require_csrf)],
    )
    def archive_conversation(request: Request, slug: str, conversation_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            next_conversation = bench.workspace.archive_conversation(
                matter.matter_id,
                conversation_id,
                context.principal_id,
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter or conversation not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(
                    f"/matters/{slug}",
                    conversation=conversation_id,
                    error=str(exc),
                ),
                status_code=303,
            )
        audit(
            request,
            "conversation.archive",
            "success",
            context=context,
            matter=matter,
            object_type="conversation",
            object_id=conversation_id,
            details={"state": "archived"},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}",
                conversation=next_conversation.conversation_id,
                notice="Conversation archived",
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/conversations/{conversation_id}/restore",
        dependencies=[Depends(require_csrf)],
    )
    def restore_conversation(request: Request, slug: str, conversation_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            conversation = bench.workspace.restore_conversation(
                matter.matter_id,
                conversation_id,
                context.principal_id,
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter or conversation not found") from exc
        audit(
            request,
            "conversation.restore",
            "success",
            context=context,
            matter=matter,
            object_type="conversation",
            object_id=conversation_id,
            details={"state": "active"},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}",
                conversation=conversation.conversation_id,
                notice="Conversation restored",
            ),
            status_code=303,
        )

    def owner_conversation(
        request: Request, slug: str, conversation_id: str
    ) -> tuple[object, object, object]:
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        membership = bench.workspace.membership(matter.matter_id, context.principal_id)
        if membership.role != "owner":
            audit(
                request,
                "conversation.delete",
                "denied",
                context=context,
                matter=matter,
                object_type="conversation",
                object_id=conversation_id,
            )
            raise HTTPException(
                403, "Only the matter owner can permanently delete conversations."
            )
        conversation = bench.workspace.get_conversation_any(
            matter.matter_id, conversation_id
        )
        return context, matter, conversation

    @app.get(
        "/matters/{slug}/conversations/{conversation_id}/delete",
        response_class=HTMLResponse,
    )
    def delete_conversation_page(
        request: Request,
        slug: str,
        conversation_id: str,
        error: str = Query("", max_length=240),
    ):
        try:
            _context, matter, conversation = owner_conversation(
                request, slug, conversation_id
            )
            counts = bench.workspace.conversation_content_counts(
                matter.matter_id, conversation_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter or conversation not found") from exc
        return templates.TemplateResponse(
            request=request,
            name="workbench_delete_conversation.html",
            context={
                **base_context(request, matter),
                "matter": matter,
                "conversation": conversation,
                "counts": counts,
                "error": error,
            },
        )

    @app.post(
        "/matters/{slug}/conversations/{conversation_id}/delete",
        dependencies=[Depends(require_csrf)],
    )
    def delete_conversation(
        request: Request,
        slug: str,
        conversation_id: str,
        confirmed_title: str = Form("", max_length=120),
        acknowledge: str = Form("", max_length=8),
    ):
        try:
            context, matter, _conversation = owner_conversation(
                request, slug, conversation_id
            )
            result = bench.workspace.delete_conversation(
                matter.matter_id,
                conversation_id,
                context.principal_id,
                confirmed_title=confirmed_title,
                acknowledged=acknowledge == "yes",
            )
        except KeyError as exc:
            raise HTTPException(404, "Matter or conversation not found") from exc
        except WorkspaceProblem as exc:
            audit(
                request,
                "conversation.delete",
                "failure",
                context=context,
                matter=matter,
                object_type="conversation",
                object_id=conversation_id,
                details={"state": "active"},
            )
            return RedirectResponse(
                _query_url(
                    f"/matters/{slug}/conversations/{conversation_id}/delete",
                    error=str(exc),
                ),
                status_code=303,
            )
        audit(
            request,
            "conversation.delete",
            "success",
            context=context,
            matter=matter,
            object_type="conversation",
            object_id=conversation_id,
            details={"state": "deleted", "count": result.message_count},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}",
                conversation=result.next_conversation_id,
                notice="Conversation permanently deleted",
            ),
            status_code=303,
        )

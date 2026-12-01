"""Authorized HTML partial route for the Split-Pane Evidence Studio."""
from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse


def install_evidence_studio_routes(
    app,
    *,
    bench,
    authorized_matter,
    auth_context,
    templates,
    audit,
) -> None:
    """Register the server-rendered citation support partial route."""

    @app.get("/matters/{slug}/support/{support_token}", response_class=HTMLResponse)
    def evidence_studio_support_partial(
        request: Request,
        slug: str,
        support_token: str,
        conversation: str = "",
        play: bool = False,
        entity_return_to: str = "",
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        try:
            support_view = bench.support(
                matter,
                support_token,
                conversation_id=conversation or None,
                autoplay=play,
            )
        except KeyError as exc:
            raise HTTPException(404, "Source support is unavailable") from exc
        audit(
            request,
            "evidence_studio_support_open",
            "success",
            context=context,
            matter=matter,
        )
        close_href = f"/matters/{matter.slug}" + (f"?conversation={conversation}" if conversation else "")
        support_query = f"support={support_token}" + (f"&conversation={conversation}" if conversation else "")
        support_return_to = f"/matters/{matter.slug}?{support_query}#support-pane"
        response = templates.TemplateResponse(
            request,
            "workbench_support_pane.html",
            {
                "request": request,
                "matter": matter,
                "support": support_view,
                "csrf_token": getattr(context, "csrf_token", "")
                or (context.session.csrf_token if getattr(context, "session", None) else ""),
                "entity_return_to": entity_return_to,
                "support_close_href": close_href,
                "support_return_to": support_return_to,
            },
        )
        response.headers["Cache-Control"] = "no-store"
        return response

"""Read-only review of a specific legacy upload, within matter membership."""
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse


def install_upload_review(app, *, bench, authorized_matter, auth_context, templates, base_context):
    @app.get("/matters/{slug}/upload-review/{session_id}/{item_id}", response_class=HTMLResponse)
    def upload_review(request: Request, slug: str, session_id: str, item_id: str):
        actor = auth_context(request).principal_id
        try:
            matter = authorized_matter(request, slug)
            item = bench.workspace._review_upload_item(
                matter.matter_id, actor, session_id, item_id,
            )
        except KeyError as exc:
            raise HTTPException(404, "Upload item not found") from exc
        return templates.TemplateResponse(request=request, name="workbench_upload_review.html",
            context={**base_context(request, matter), "matter": matter, "upload_item": item},
            headers={"Cache-Control": "no-store"})

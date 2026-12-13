"""Current trial preparation projections, private counsel edits and outline downloads."""
from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from .trial_chapters import outline
from .trial_review_repository import TrialConflict
from .trial_theory import ASSESSMENTS, build_trial_review, edit_review
from .work_product_exports import ExportProblem
from .workbench_assistant import WorkbenchToolBackend

_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_FORMATS = {"md": "text/markdown", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


def install_trial_review(app, *, bench, authorized_matter, auth_context, refresh_authority,
                         require_csrf, templates, base_context):
    ctx = app.state.app_context

    def scope(request, slug):
        context = auth_context(request)
        matter = authorized_matter(request, slug)

        def check():
            return refresh_authority(request, slug, context, False)

        check()
        return matter, WorkbenchToolBackend(bench, context.principal_id), context, check

    def page(request, slug, *, theory="", error="", attempted="", status=200):
        matter, backend, _, check = scope(request, slug)
        try:
            review = build_trial_review(backend, matter.matter_id, include_edits=True, theory=theory)
        except (KeyError, PermissionError):
            raise HTTPException(404, "Matter unavailable.") from None
        except TrialConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        if "application/json" in request.headers.get("accept", ""):
            response = JSONResponse(review if not error else {"error": error, "attempted": attempted},
                                    headers=_HEADERS, status_code=status)
        else:
            response = templates.TemplateResponse(
                request=request, name="workbench_trial_review.html",
                context={**base_context(request, matter), "matter": matter, "trial": review,
                         "assessments": ASSESSMENTS, "theory": theory, "attempted": attempted, "error": error},
                headers=_HEADERS, status_code=status)
        check()
        return ctx.transfer_matter_response_lease(request, response)

    def save(request, slug, kind, object_id, revision, ordinal, body):
        matter, backend, context, check = scope(request, slug)
        try:
            edit_review(backend, matter.matter_id, kind=kind, object_id=object_id,
                        expected_revision=revision, ordinal=ordinal, body=body,
                        request_id=request.state.request_id, check_authority=check,
                        session_id=context.session.session_id if context.session else None)
        except (KeyError, PermissionError):
            raise HTTPException(404, "Matter unavailable.") from None
        except ValueError as exc:
            return page(request, slug, error=str(exc), attempted=body, status=409 if isinstance(exc, TrialConflict) else 400)
        return RedirectResponse(f"/matters/{slug}/trial-review#review-{object_id}", status_code=303, headers=_HEADERS)

    @app.get("/matters/{slug}/trial-review", dependencies=[Depends(ctx.require_matter_response_lease)])
    def trial_review(request: Request, slug: str):
        return page(request, slug)

    @app.post("/matters/{slug}/trial-review/stress", dependencies=[Depends(require_csrf), Depends(ctx.require_matter_response_lease)])
    def compare_theory(request: Request, slug: str, theory: str = Form(..., max_length=2000)):
        return page(request, slug, theory=theory.strip())

    @app.post("/matters/{slug}/trial-review/elements/{element_id}", dependencies=[Depends(require_csrf), Depends(ctx.require_matter_response_lease)])
    def assess_element(request: Request, slug: str, element_id: str, expected_revision: int = Form(..., ge=0),
                       assessment: str = Form(..., max_length=32)):
        return save(request, slug, "element", element_id, expected_revision, 0, assessment)

    @app.post("/matters/{slug}/trial-review/chapters/{chapter_id}", dependencies=[Depends(require_csrf), Depends(ctx.require_matter_response_lease)])
    def edit_question(request: Request, slug: str, chapter_id: str, expected_revision: int = Form(..., ge=0),
                      index: int = Form(..., ge=0, le=3), question: str = Form(..., max_length=2000)):
        return save(request, slug, "chapter", chapter_id, expected_revision, index, question)

    @app.get("/matters/{slug}/trial-review/chapters/{chapter_id}.{format_name}",
             dependencies=[Depends(ctx.require_matter_response_lease)])
    def chapter_download(request: Request, slug: str, chapter_id: str, format_name: str):
        matter, backend, _, check = scope(request, slug)
        if format_name not in _FORMATS:
            raise HTTPException(404, "Unknown format.")
        try:
            review = build_trial_review(backend, matter.matter_id, include_edits=True)
            chapter = next((c for c in review["chapters"] if c["chapter_id"] == chapter_id), None)
            if not chapter:
                raise HTTPException(404, "The chapter no longer has current support.")
            body = outline(chapter, format_name)
        except (KeyError, PermissionError):
            raise HTTPException(404, "Matter unavailable.") from None
        except (ExportProblem, ValueError):
            raise HTTPException(409, "The outline could not be prepared. Check the current accounts.") from None
        check()
        ctx.audit(request, "trial_review.export_outline", "success", context=auth_context(request), matter=matter,
                  object_type="chapter", object_id=chapter_id)
        response = Response(body, media_type=_FORMATS[format_name],
                        headers={**_HEADERS, "Content-Disposition": f'attachment; filename="outline.{format_name}"'})
        return ctx.transfer_matter_response_lease(request, response)

"""Deliver local review projections through the established response-lease and CSRF boundary."""
from __future__ import annotations

from contextlib import contextmanager
import io
from threading import Lock
import zipfile

from fastapi import Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response

from .case_lifecycle_authority import require_current_session_authority
from .portable_matter import MAX_PACKAGE_BYTES
from .portable_restore import export_matter, restore_matter
from .production_delta import fact_pack
from .review_sweep import ReviewSweep
from .store_records import WorkspaceProblem
from .trial_dossier import dossier
from .work_product_exports import ExportProblem
from .workbench_assistant import WorkbenchToolBackend

_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_HANDOFF_LIMIT = 2


def install_dossier(app, *, refresh_authority):
    ctx = app.state.app_context
    bench, authorized_matter = ctx.bench, ctx.authorized_matter
    sweep = bench.review_sweep = ReviewSweep(bench)
    handoffs = set()
    handoff_lock = Lock()
    lease = Depends(ctx.require_matter_response_lease)
    csrf = Depends(ctx.require_csrf)

    @contextmanager
    def handoff(actor):
        # Exports are owner-only. One slot per principal also serializes
        # exports of a given matter, even from different browser sessions.
        with handoff_lock:
            if actor in handoffs or len(handoffs) >= _HANDOFF_LIMIT:
                raise HTTPException(429, "A package is being processed. Try again later.")
            handoffs.add(actor)
        try:
            yield
        finally:
            with handoff_lock:
                handoffs.remove(actor)

    def scope(request, slug):
        context = ctx.auth_context(request)
        matter = authorized_matter(request, slug)
        def check():
            refresh_authority(request, slug, context, False)
        check()
        return matter, context, check

    def review(matter, actor, *, wait=False):
        try:
            data = dossier(WorkbenchToolBackend(bench, actor), matter.matter_id, wait=wait)
            data["sweep"] = sweep.status(matter.matter_id, actor, data["basis"])
            return data
        except (KeyError, PermissionError):
            raise HTTPException(404, "Matter unavailable.") from None
        except (ValueError, WorkspaceProblem, OSError):
            raise HTTPException(409, "The source selection could not be verified. Refresh the matter.") from None

    @app.get("/matters/{slug}/dossier", dependencies=[lease])
    def review_dossier(request: Request, slug: str):
        matter, context, check = scope(request, slug)
        data = review(matter, context.principal_id)
        if "application/json" in request.headers.get("accept", ""):
            response = JSONResponse(data, headers=_HEADERS)
        else:
            response = ctx.templates.TemplateResponse(request=request, name="workbench_dossier.html",
                context={**ctx.base_context(request, matter), "matter": matter, "data": data,
                         "is_owner": context.principal_id == matter.owner_id}, headers=_HEADERS)
        check()
        return ctx.transfer_matter_response_lease(request, response)

    @app.post("/matters/{slug}/dossier/sweep", dependencies=[csrf, lease])
    def schedule_review(request: Request, slug: str, action: str = Form(...),
                        generation: int = Form(..., ge=0), budget: int = Form(20, ge=1, le=1000)):
        matter, context, check = scope(request, slug)
        try:
            sweep.submit(matter.matter_id, context.principal_id, action, generation, budget)
            check()
        except (KeyError, PermissionError):
            raise HTTPException(404, "Matter unavailable.") from None
        except (ValueError, WorkspaceProblem):
            raise HTTPException(409, "Review changed or could not be scheduled. Refresh the dossier.") from None
        return RedirectResponse(f"/matters/{slug}/dossier#sweep", status_code=303, headers=_HEADERS)

    @app.post("/matters/{slug}/dossier/appendix", dependencies=[csrf, lease])
    def review_appendix(request: Request, slug: str, selected: list[str] = Form(...)):
        matter, context, check = scope(request, slug)
        data = review(matter, context.principal_id, wait=True)
        current = {row["id"]: row for row in data["candidates"]}
        if not selected or len(set(selected)) != len(selected) or not set(selected) <= current.keys():
            raise HTTPException(409, "Check the currently supported rows before exporting.")
        try:
            files = fact_pack([dict(current[k], approved=True) for k in selected])
        except (ExportProblem, ValueError):
            raise HTTPException(409, "The appendix could not be verified.") from None
        body = io.BytesIO()
        with zipfile.ZipFile(body, "w", compression=zipfile.ZIP_DEFLATED) as package:
            for extension, content in files.items():
                package.writestr("appendix." + extension, content)
        check()
        ctx.audit(request, "trial_review.export_appendix", "success", context=context, matter=matter,
                  object_type="matter", object_id=matter.matter_id, details={"count": len(selected)})
        return ctx.transfer_matter_response_lease(request, Response(body.getvalue(), media_type="application/zip",
            headers={**_HEADERS, "Content-Disposition": 'attachment; filename="review-appendix.zip"'}))

    @app.post("/matters/{slug}/portable", dependencies=[csrf, lease])
    def export_portable(request: Request, slug: str, passphrase: str = Form(...)):
        matter, context, check = scope(request, slug)
        if context.principal_id != matter.owner_id:
            raise HTTPException(403, "Only the current owner can prepare a handoff.")
        try:
            with handoff(context.principal_id):
                body = export_matter(bench, matter.matter_id, context.principal_id, passphrase)
                check()
        except (KeyError, PermissionError):
            raise HTTPException(404, "Matter unavailable.") from None
        except (ValueError, OSError, WorkspaceProblem):
            raise HTTPException(409, "Check the passphrase length, package budget, original integrity and active matter status.") from None
        return ctx.transfer_matter_response_lease(request, Response(body, media_type="application/octet-stream",
            headers={**_HEADERS, "Content-Disposition": 'attachment; filename="review.exculpata-matter"'}))

    @app.post("/matters/restore-package", dependencies=[csrf])
    def reopen_package(request: Request, package: UploadFile = File(...),
                       passphrase: str = Form(...), name: str = Form(..., min_length=1, max_length=140)):
        context = ctx.auth_context(request)
        actor = context.principal_id

        def check_session():
            if context.session is not None:
                try:
                    require_current_session_authority(bench.workspace, actor, context.session.session_id, False)
                except WorkspaceProblem:
                    raise PermissionError("Sign in again to open a package.") from None

        try:
            if package.size is None or not 0 < package.size <= MAX_PACKAGE_BYTES:
                raise HTTPException(413, "Package exceeds the handoff size limit.")
            with handoff(actor):
                check_session()
                matter = restore_matter(bench, actor, package.file, passphrase, name=name, check_session=check_session)
                refresh_authority(request, matter.slug, context, False)
        except (KeyError, PermissionError):
            raise HTTPException(403, "Cannot create the working copy.") from None
        except (ValueError, OSError, WorkspaceProblem):
            raise HTTPException(400, "Package authentication, verification or import failed. Check for an incomplete working copy.") from None
        return RedirectResponse(f"/matters/{matter.slug}/dossier", status_code=303, headers=_HEADERS)

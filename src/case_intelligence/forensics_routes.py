"""Inspect a verified source or promote a selected child through normal intake."""
from __future__ import annotations

from io import BytesIO
from pathlib import PurePosixPath

import anyio
from fastapi import Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.datastructures import Headers

from .artifact_inspection import get_artifact_report
from .case_assistant_calculations import AssistantAccessError
from .discovery_forensics import inspect_document, materialize_child
from .workbench_assistant import WorkbenchToolBackend
from .upload_contracts import UploadProblem, canonical_media_type

_MAX_CONCURRENT_FORENSICS = 2


def _importable(row):
    if row["status"] != "admitted":
        return False
    try:
        return bool(canonical_media_type(PurePosixPath(row["name"]).suffix))
    except UploadProblem:
        return False


def install_forensics_routes(app, *, bench, authorized_matter, auth_context, refresh_authority,
                             templates, audit, require_csrf, upload_sources):
    ctx = app.state.app_context
    forensics_capacity = anyio.CapacityLimiter(_MAX_CONCURRENT_FORENSICS)
    app.state.forensics_capacity = forensics_capacity

    def resolve(request, slug, token):
        matter = authorized_matter(request, slug)
        store = bench.source_store(matter)
        try:
            document = store.get_by_action_token(token)
        except KeyError as exc:
            raise HTTPException(404, "Source not found") from exc
        return matter, store, document

    @app.get("/matters/{slug}/sources/{token}/forensics", response_class=HTMLResponse,
             dependencies=[Depends(ctx.require_matter_response_lease)])
    async def review_original(request: Request, slug: str, token: str):
        actor = auth_context(request)
        matter, store, document = resolve(request, slug, token)
        override = getattr(request.state, "administrator_matter_override", None) == matter.matter_id
        if forensics_capacity.borrowed_tokens >= forensics_capacity.total_tokens:
            raise HTTPException(503, "Original inspection is busy. Try again shortly.", headers={"Retry-After": "3"})

        def _inspect():
            return (inspect_document(store, document) if override else get_artifact_report(
                WorkbenchToolBackend(bench, actor.principal_id), matter.matter_id, document,
            ))

        try:
            report = await anyio.to_thread.run_sync(_inspect, limiter=forensics_capacity)
        except AssistantAccessError as exc:
            raise HTTPException(404, "Source not found") from exc
        fresh = refresh_authority(request, slug, actor, override)
        if fresh.matter_id != matter.matter_id:
            raise HTTPException(404, "Matter not found")
        audit(request, "source.inspect_original", "success", matter=matter, context=actor,
              object_type="source", object_id=document.document_id,
              details={"count": len(report["findings"]), "state": report["status"]})
        if "application/json" in request.headers.get("accept", ""):
            response = JSONResponse(report)
        else:
            response = templates.TemplateResponse(
                request, "workbench_forensics.html", {
                    **ctx.base_context(request, matter), "matter": matter, "document": document, "token": token,
                    "report": report, "importable": _importable, "can_add": not override,
                },
            )
        response.headers["Cache-Control"] = "no-store"
        return ctx.transfer_matter_response_lease(request, response)

    @app.post("/matters/{slug}/sources/{token}/forensics/import", dependencies=[Depends(require_csrf)])
    def add_member_source(request: Request, slug: str, token: str,
                          occurrence: str = Form(..., pattern="^[a-f0-9]{64}$")):
        actor = auth_context(request)
        matter, store, document = resolve(request, slug, token)
        if getattr(request.state, "administrator_matter_override", None) == matter.matter_id:
            raise HTTPException(403, "Administrator review is read-only until you join the case team.")

        def check_membership():
            fresh = refresh_authority(request, slug, actor, False)
            if fresh.matter_id != matter.matter_id:
                raise HTTPException(404, "Matter not found")

        check_membership()
        try:
            child, data = materialize_child(store, document, occurrence)
            if not _importable(child):
                raise ValueError("Not an intake document")
        except ValueError as exc:
            raise HTTPException(409, "Reinspect the original. This member is unavailable.") from exc
        check_membership()
        member = PurePosixPath(child["name"])
        mime = canonical_media_type(member.suffix)
        name = f"{occurrence}-{member.name}"
        if len(name.encode()) > 240:
            name = f"{occurrence}{member.suffix}"
        with BytesIO(data) as stream:
            upload = UploadFile(file=stream, filename=name, size=len(data), headers=Headers({"content-type": mime}))
            return upload_sources(request, slug, [upload], f"Member of {document.document_id} · {document.digest}")

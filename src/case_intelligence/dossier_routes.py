"""Deliver local review projections through the established response-lease and CSRF boundary."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import io
from pathlib import Path
import tempfile
from threading import Lock
import uuid
import zipfile

import anyio
from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.datastructures import FormData, Headers, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from python_multipart.multipart import parse_options_header

from .case_lifecycle_authority import require_current_session_authority
from .matter_memory import MemoryConflict, SECTIONS, project_memory
from .portable_matter import upload_limit
from .portable_restore import export_matter, require_handoff_owner, restore_matter
from .production_delta import fact_pack
from .review_sweep import ReviewSweep
from .store_records import WorkspaceProblem
from .trial_dossier import dossier
from .export_contracts import ExportProblem
from .workbench_assistant import WorkbenchToolBackend
from .workbench_proof import replay_saved_proof

_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_HANDOFF_LIMIT = 2


class _ManagedHandoffMultipartParser(MultiPartParser):
    """Verify CSRF, quota and capacity before spooling handoff bytes inside managed storage."""

    def __init__(self, headers, stream, *, staging_dir: Path, max_file_bytes: int,
                 verify_csrf, check_capacity):
        super().__init__(headers, stream, max_files=1, max_fields=8, max_part_size=4096)
        self._staging_dir = staging_dir
        self._max_file_bytes = max_file_bytes
        self._verify_csrf = verify_csrf
        self._check_capacity = check_capacity
        self._csrf_checked = False
        self._file_bytes = 0
        self._last_checked_bytes = 0

    def on_headers_finished(self) -> None:
        super().on_headers_finished()
        if self._current_part.file is None:
            return
        # Close Starlette's default /tmp spool before any file bytes are written.
        default_spool = self._files_to_close_on_error.pop()
        default_spool.close()
        if not self._csrf_checked:
            submitted = self.headers.get("x-csrf-token") or next(
                (v for k, v in self.items if k == "csrf_token" and isinstance(v, str)), None,
            )
            self._verify_csrf(submitted)
            self._csrf_checked = True
        managed_spool = tempfile.SpooledTemporaryFile(max_size=self.spool_max_size, dir=self._staging_dir)
        self._files_to_close_on_error.append(managed_spool)
        self._current_part.file.file = managed_spool

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._current_part.file is not None:
            self._file_bytes += end - start
            if self._file_bytes > self._max_file_bytes:
                raise HTTPException(413, "Package exceeds the handoff size limit.")
            if (self._file_bytes > self.spool_max_size
                    and self._file_bytes - self._last_checked_bytes >= self.spool_max_size):
                self._check_capacity(self._file_bytes)
                self._last_checked_bytes = self._file_bytes
        super().on_part_data(data, start, end)


class HandoffResponse(StreamingResponse):
    """Keep the file and admission slot through delivery, including disconnects."""

    def __init__(self, stream, check):
        self.resources = ExitStack()
        size = stream.seek(0, 2)
        stream.seek(0)

        async def chunks():
            remaining = size
            while remaining:
                block = await anyio.to_thread.run_sync(stream.read, min(remaining, 1024**2))
                if not block:
                    raise OSError("Encrypted handoff ended during delivery.")
                await anyio.to_thread.run_sync(check)
                remaining -= len(block)
                yield block

        headers = {**_HEADERS, "Content-Length": str(size),
                   "Content-Disposition": 'attachment; filename="review.exculpata-matter"'}
        super().__init__(chunks(), media_type="application/octet-stream", headers=headers)

    async def __call__(self, scope, receive, send):
        async def send_and_release(message):
            if "body" in message and not message.get("more_body", False):
                self.resources.close()
            await send(message)

        with self.resources:
            await super().__call__(scope, receive, send_and_release)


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

    def _memory_answer_verifier(matter, actor_id):
        store = bench.source_store(matter)

        def _verify(payload) -> bool:
            assistant = payload.get("case_assistant") or {}
            if assistant.get("proof_bundle"):
                try:
                    replay_saved_proof(bench, matter, actor_id, payload)
                    return True
                except (ValueError, OSError, KeyError, TypeError, IndexError):
                    return False
            claims = payload.get("claims") or ()
            try:
                with store.mutation_guard():
                    for claim in claims:
                        for cite in claim.get("citations") or ():
                            doc_id = str(cite.get("document_id") or "")
                            if not doc_id:
                                continue
                            doc = store.get(doc_id)
                            version = str(cite.get("source_version_id") or "")
                            if version and doc.version_id != version:
                                return False
                            store.source_path(doc_id, verify_digest=True)
            except (KeyError, OSError, RuntimeError, ValueError):
                return False
            return True

        return _verify

    @app.get("/matters/{slug}/dossier", dependencies=[lease])
    def review_dossier(request: Request, slug: str):
        matter, context, check = scope(request, slug)
        params = request.query_params
        memory = None
        if any(k in params for k in ("memory", "memory_revision", "memory_offset")):
            try:
                offset = int(params.get("memory_offset", "0"))
                revision = params.get("memory_revision")
                if (offset and not revision) or len(params.getlist("memory_revision")) > 1:
                    raise ValueError("Missing or ambiguous receipt.")
                memory = project_memory(
                    bench.workspace, matter.matter_id, context.principal_id,
                    include=params.getlist("memory"), expected_revision=revision,
                    offset=offset, limit=10,
                    verify_answer=_memory_answer_verifier(matter, context.principal_id),
                )
            except (KeyError, PermissionError):
                raise HTTPException(404, "Matter unavailable.") from None
            except (MemoryConflict, WorkspaceProblem):
                raise HTTPException(409, "Saved work changed or is unavailable. Refresh the dossier.") from None
            except ValueError:
                raise HTTPException(400, "Choose available sections and a current page.") from None
        data = review(matter, context.principal_id)
        if memory is not None:
            data["memory"] = memory
        if "application/json" in request.headers.get("accept", ""):
            response = JSONResponse(data, headers=_HEADERS)
        else:
            response = ctx.templates.TemplateResponse(request=request, name="workbench_dossier.html",
                context={**ctx.base_context(request, matter), "matter": matter, "data": data,
                         "memory_sections": SECTIONS, "memory": memory,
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
    def export_portable(request: Request, slug: str, passphrase: str = Form(..., max_length=1024)):
        matter, context, check = scope(request, slug)
        if context.principal_id != matter.owner_id:
            raise HTTPException(403, "Only the current owner can prepare a handoff.")

        def current_owner():
            check()
            require_handoff_owner(bench.workspace, matter.matter_id, context.principal_id)

        try:
            with ExitStack() as resources:
                resources.enter_context(handoff(context.principal_id))
                body = export_matter(bench, matter.matter_id, context.principal_id, passphrase, True)
                stream = resources.enter_context(io.BytesIO(body) if isinstance(body, bytes) else body)
                current_owner()
                response = HandoffResponse(stream, current_owner)
                ctx.transfer_matter_response_lease(request, response)
                response.resources = resources.pop_all()
                return response
        except (KeyError, PermissionError):
            raise HTTPException(404, "Matter unavailable.") from None
        except (ValueError, OSError, WorkspaceProblem):
            raise HTTPException(409, "Check the passphrase length, package budget, original integrity and active matter status.") from None

    async def _parse_managed_handoff(request: Request):
        context = ctx.auth_context(request)
        actor = context.principal_id
        if context.session is not None:
            try:
                require_current_session_authority(bench.workspace, actor, context.session.session_id, False)
            except WorkspaceProblem:
                raise HTTPException(403, "Sign in again to open a package.") from None
        content_type, _ = parse_options_header(request.headers.get("content-type") or "")
        quota_limit = upload_limit(bench.storage_policy.matter_quota_bytes)
        reservation_key = f"handoff-upload-{uuid.uuid4().hex}"
        with handoff(actor):
            if content_type != b"multipart/form-data":
                yield
                return
            identity = app.state.identity

            class _InvalidHandoffCsrf(Exception):
                def __init__(self, submitted):
                    self.submitted = submitted

            def _verify_csrf(submitted):
                if not identity.csrf_valid(context, submitted):
                    raise _InvalidHandoffCsrf(submitted)

            def _reserve_upload_bytes(amount: int) -> None:
                needed = max(int(amount), 1)
                with bench._storage_reservation_lock:
                    existing = bench._preservation_reservations.get(reservation_key, 0)
                    delta = needed - existing
                    if delta > 0:
                        try:
                            bench.storage.ensure_capacity(
                                bench.workspace.pending_upload_bytes() + bench._playback_reserved_bytes() + delta
                            )
                        except RuntimeError as exc:
                            raise HTTPException(507, "Managed storage does not have enough protected capacity.") from exc
                        bench._preservation_reservations[reservation_key] = needed

            raw_length = request.headers.get("content-length")
            if raw_length and raw_length.isdigit():
                declared = int(raw_length)
                if declared > quota_limit + 1024**2:
                    raise HTTPException(413, "Package exceeds the handoff size limit.")
                if declared > 1024**2:
                    _reserve_upload_bytes(declared)

            form: FormData | None = None
            try:
                with tempfile.TemporaryDirectory(prefix="handoff-upload-", dir=bench.storage.root) as staging:
                    parser = _ManagedHandoffMultipartParser(
                        Headers(raw=request.headers.raw),
                        request.stream(),
                        staging_dir=Path(staging),
                        max_file_bytes=quota_limit,
                        verify_csrf=_verify_csrf,
                        check_capacity=_reserve_upload_bytes,
                    )
                    try:
                        form = await parser.parse()
                    except _InvalidHandoffCsrf as exc:
                        request._form = FormData([("csrf_token", exc.submitted)]) if exc.submitted is not None else FormData()
                        await ctx.require_csrf(request, x_csrf_token=None)
                        raise HTTPException(403, "This form expired. Refresh the page and try again.") from None
                    except MultiPartException as exc:
                        raise HTTPException(400, exc.message) from None
                    request._form = form
                    request.state.handoff_form = form
                    yield
            finally:
                if form is not None:
                    await form.close()
                with bench._storage_reservation_lock:
                    bench._preservation_reservations.pop(reservation_key, None)

    @app.post("/matters/restore-package", dependencies=[Depends(_parse_managed_handoff), csrf])
    def reopen_package(request: Request):
        context = ctx.auth_context(request)
        actor = context.principal_id
        form = getattr(request.state, "handoff_form", None)
        if form is None:
            raise HTTPException(422, "Upload an encrypted package with a name and passphrase.")
        package = form.get("package")
        passphrase = form.get("passphrase")
        name = form.get("name")
        if (not isinstance(package, UploadFile) or not isinstance(passphrase, str)
                or not isinstance(name, str) or len(passphrase) > 1024 or not 1 <= len(name) <= 140):
            raise HTTPException(422, "Upload an encrypted package with a valid name and passphrase.")

        def check_session():
            if context.session is not None:
                try:
                    require_current_session_authority(bench.workspace, actor, context.session.session_id, False)
                except WorkspaceProblem:
                    raise PermissionError("Sign in again to open a package.") from None

        try:
            quota_limit = upload_limit(bench.storage_policy.matter_quota_bytes)
            if package.size is None or not 0 < package.size <= quota_limit:
                raise HTTPException(413, "Package exceeds the handoff size limit.")
            check_session()
            matter = restore_matter(bench, actor, package.file, passphrase, name=name, check_session=check_session)
            refresh_authority(request, matter.slug, context, False)
        except (KeyError, PermissionError):
            raise HTTPException(403, "Cannot create the working copy.") from None
        except (ValueError, OSError, WorkspaceProblem):
            raise HTTPException(400, "Package authentication, verification or import failed. Check for an incomplete working copy.") from None
        return RedirectResponse(f"/matters/{matter.slug}/dossier", status_code=303, headers=_HEADERS)

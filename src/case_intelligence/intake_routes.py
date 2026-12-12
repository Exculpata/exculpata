"""Intake routes for the local review workspace."""
from __future__ import annotations

from case_intelligence.legacy_names import LEGACY_STEM
import json
import logging
import re
import sqlite3
import uuid
from urllib.parse import quote_plus
import anyio
from fastapi import Depends, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from .managed_storage import format_bytes
from .malware_scan import scanner_status
from .loose_file_preflight import evaluate_loose_file_preflight
from .source_admission import display_load_file_reason, is_stored_load_file
from .intake_receipts import IntakeReceipts, IntakeUploadResumeMismatch
from .intake_receipt_exports import export_intake_receipt, LABELS as INTAKE_LABELS
from .pilot_uploads import (
    MEDIA_TYPES,
    MAX_FILES,
    MAX_UPLOAD_CHUNK_BYTES,
    MAX_UPLOAD_INTAKE_ITEMS,
    MAX_UPLOAD_SESSION_ITEMS,
    PilotStore,
    UploadProblem,
    LoadFileUploadProblem,
    canonical_media_type,
    is_media_type,
    maximum_file_bytes,
)
from .workspace_store import MatterRecord, WorkspaceProblem
from .work_product_exports import ExportProblem


def install_intake_routes(
    app, *, MAX_UPLOAD_PREFLIGHT_REQUEST_BYTES, _query_url, audit, auth_context,
    authorized_matter, base_context, bench, download_response, reconcile_upload_session,
    recording_decision_capacity, recording_decision_limit, recording_decisions_pending,
    require_csrf, require_csrf_header, require_matter_response_lease, response_lease_matter,
    templates, upload_compact_projection, upload_delta_projection, upload_projection,
):
    async def read_intake_json(request: Request, *, maximum=MAX_UPLOAD_PREFLIGHT_REQUEST_BYTES) -> dict:
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > maximum:
                raise HTTPException(413, "The selected-file receipt batch is too large.")
            raw.extend(chunk)
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise HTTPException(400, "The selected-file receipt could not be read.") from exc
        if not isinstance(payload, dict):
            raise HTTPException(400, "The selected-file receipt request is invalid.")
        return payload

    def intake_response(matter: MatterRecord, receipt: dict, *, status_code: int = 200):
        return JSONResponse({**receipt, "receipt_url": f"/matters/{matter.slug}/intake/{receipt['receipt_id']}"},
            status_code=status_code, headers={"Cache-Control": "no-store"})

    @app.post("/matters/{slug}/intake-receipts", dependencies=[Depends(require_csrf_header)])
    async def record_intake_selection(request: Request, slug: str):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        payload = await read_intake_json(request)
        try:
            receipt = await run_in_threadpool(IntakeReceipts(bench.workspace).create, matter.matter_id, context.principal_id,
                selection_key=payload.get("selection_key"), selection_fingerprint=payload.get("selection_fingerprint"),
                selected_count=payload.get("selected_count"), eligible_indexes=payload.get("eligible_indexes"),
                collection_name=payload.get("collection_name") or "Uploaded sources")
        except KeyError as exc:
            raise HTTPException(404, "Selection receipt not found") from exc
        except (WorkspaceProblem, TypeError) as exc:
            return JSONResponse({"message": str(exc) if isinstance(exc, WorkspaceProblem) else "The selection receipt is invalid."},
                status_code=409, headers={"Cache-Control": "no-store"})
        audit(request, "source.intake_receipt_create", "success", context=context, matter=matter,
            object_type="matter", object_id=matter.matter_id, details={"count": receipt["selected_count"]})
        return intake_response(matter, receipt, status_code=201)

    @app.post("/matters/{slug}/intake-receipts/{receipt_id}/items", dependencies=[Depends(require_csrf_header)])
    async def record_intake_items(request: Request, slug: str, receipt_id: str):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        payload = await read_intake_json(request)
        capability = await run_in_threadpool(scanner_status, bench.malware_scanner)
        try:
            receipt = await run_in_threadpool(IntakeReceipts(bench.workspace).append, matter.matter_id, context.principal_id, receipt_id,
                start=payload.get("start"), files=payload.get("files"), reviewed_states=payload.get("reviewed_states"),
                document_limit=bench.storage_policy.document_file_bytes, media_limit=bench.storage_policy.media_file_bytes,
                malware_scan_mode=bench.malware_scan_mode, scanner_ready=capability.ready)
        except KeyError as exc:
            raise HTTPException(404, "Selection receipt not found") from exc
        except WorkspaceProblem as exc:
            return JSONResponse({"message": str(exc)}, status_code=409, headers={"Cache-Control": "no-store"})
        return intake_response(matter, receipt)

    @app.post("/matters/{slug}/intake-receipts/{receipt_id}/seal", dependencies=[Depends(require_csrf_header)])
    def finish_intake_receipt(request: Request, slug: str, receipt_id: str):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        try:
            receipt = IntakeReceipts(bench.workspace).seal(matter.matter_id, context.principal_id, receipt_id)
        except KeyError as exc:
            raise HTTPException(404, "Selection receipt not found") from exc
        except WorkspaceProblem as exc:
            return JSONResponse({"message": str(exc)}, status_code=409, headers={"Cache-Control": "no-store"})
        return intake_response(matter, receipt)

    @app.get("/matters/{slug}/intake-receipts/{receipt_id}")
    def intake_receipt_status(request: Request, slug: str, receipt_id: str):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        try:
            receipt = IntakeReceipts(bench.workspace).get(
                matter.matter_id, context.principal_id, receipt_id,
                administrator_override=(
                    getattr(request.state, "administrator_matter_override", None) == matter.matter_id
                ),
            )
        except KeyError as exc:
            raise HTTPException(404, "Selection receipt not found") from exc
        return intake_response(matter, receipt)

    @app.get("/matters/{slug}/intake/{receipt_id}")
    def view_intake_receipt(request: Request, slug: str, receipt_id: str,
                            page: int = Query(1, ge=1, le=100), error: str = Query('', max_length=240)):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        receipts = IntakeReceipts(bench.workspace)
        try:
            receipt = receipts.snapshot(
                matter.matter_id, context.principal_id, receipt_id, offset=(page - 1) * 100, limit=100,
                administrator_override=(
                    getattr(request.state, "administrator_matter_override", None) == matter.matter_id
                ),
            )
            rows = receipt.pop("items")
            store = bench.source_store(matter)
            for row in rows:
                row["source_url"] = ""
                if row["availability"] == "failed" and is_stored_load_file("upload", row["expected_type"], row["display_name"]):
                    row["upload_message"] = display_load_file_reason(row["upload_message"])
                if row["catalog_document_id"]:
                    try:
                        document = store.get(row["catalog_document_id"])
                        if document.version_id == row["version_id"]:
                            row["source_url"] = f"/matters/{slug}/sources/{store.action_token(document)}"
                    except KeyError:
                        pass
        except KeyError as exc:
            raise HTTPException(404, "Selection receipt not found") from exc
        return templates.TemplateResponse(request=request, name="workbench_intake_receipt.html",
            context={**base_context(request, matter), "matter": matter, "receipt": receipt,
                "receipt_items": rows, "intake_labels": INTAKE_LABELS, "page": page,
                "receipt_error": error, "can_discard_receipt": matter.owner_id == context.principal_id and not receipt['has_received_data']},
            headers={"Cache-Control": "no-store"})

    @app.post("/matters/{slug}/intake/{receipt_id}/discard", dependencies=[Depends(require_csrf)])
    def discard_intake_receipt(request: Request, slug: str, receipt_id: str, confirm: str = Form('')):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        try:
            store = bench.source_store(matter)
            # The same source lock covers upload writes plus offset commits.
            # Saved partial bytes are checked even if their earlier commit failed.
            with store._lock:
                cancelled = IntakeReceipts(bench.workspace).discard(matter.matter_id, context.principal_id,
                    receipt_id, confirmed=confirm == 'yes',
                    upload_is_empty=lambda item_id, size: store.resumable_size(item_id, expected_size=size) == 0)
                for item_id in cancelled:
                    store.discard_resumable_upload(item_id)
        except KeyError as exc:
            raise HTTPException(404, 'Selection receipt not found') from exc
        except (WorkspaceProblem, UploadProblem) as exc:
            return RedirectResponse(f'/matters/{slug}/intake/{receipt_id}?error=' + quote_plus(str(exc)), status_code=303)
        audit(request, 'source.intake_receipt_discard', 'success', context=context, matter=matter,
            object_type='matter', object_id=matter.matter_id, details={'kind': 'intake_receipt', 'count': 1})
        return RedirectResponse(f'/matters/{slug}/setup?notice=' + quote_plus('Receipt discarded.'), status_code=303)

    @app.get("/matters/{slug}/intake/{receipt_id}/export", dependencies=[Depends(require_matter_response_lease)])
    def download_intake_receipt(request: Request, slug: str, receipt_id: str,
                                format_name: str = Query("csv", alias="format", pattern="^(csv|json|markdown)$")):
        context = auth_context(request)
        matter = response_lease_matter(request, slug)
        receipts = IntakeReceipts(bench.workspace)
        try:
            receipt = receipts.snapshot(
                matter.matter_id, context.principal_id, receipt_id,
                administrator_override=(
                    getattr(request.state, "administrator_matter_override", None) == matter.matter_id
                ),
            )
            artifact = export_intake_receipt(
                receipt, format_name,
                model_notice=str(getattr(getattr(bench.generator, "client", None), "model_notice", "") or ""),
            )
        except KeyError as exc:
            raise HTTPException(404, "Selection receipt not found") from exc
        except (WorkspaceProblem, ExportProblem) as exc:
            return PlainTextResponse(str(exc), status_code=409)
        audit(request, "work_product.export", "success", context=context, matter=matter,
            object_type="matter", object_id=matter.matter_id, details={"kind": "intake_receipt", "format": format_name})
        return download_response(request, artifact)

    @app.post(
        "/matters/{slug}/upload-preflight",
        dependencies=[Depends(require_csrf_header)],
    )
    async def loose_file_upload_preflight(request: Request, slug: str):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        request_limit = MAX_UPLOAD_PREFLIGHT_REQUEST_BYTES
        content_length = request.headers.get("content-length", "")
        if content_length:
            try:
                if int(content_length) > request_limit:
                    raise ValueError
            except ValueError:
                return JSONResponse(
                    {"message": "The selected-file list is too large."},
                    status_code=413,
                    headers={"Cache-Control": "no-store"},
                )
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > request_limit:
                return JSONResponse(
                    {"message": "The selected-file list is too large."},
                    status_code=413,
                    headers={"Cache-Control": "no-store"},
                )
            raw.extend(chunk)
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, ValueError):
            return JSONResponse(
                {"message": "The selected-file list could not be read."},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        if not isinstance(payload, dict) or not isinstance(payload.get("files"), list):
            return JSONResponse(
                {"message": "Choose one or more files to review."},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        selected = payload["files"]
        if not 1 <= len(selected) <= MAX_UPLOAD_INTAKE_ITEMS:
            return JSONResponse(
                {
                    "message": (
                        f"Choose between 1 and {MAX_UPLOAD_INTAKE_ITEMS:,} files "
                        "to review."
                    )
                },
                status_code=413 if len(selected) > MAX_UPLOAD_INTAKE_ITEMS else 400,
                headers={"Cache-Control": "no-store"},
            )
        selection_nonce = payload.get("selection_nonce")
        if "selection_nonce" in payload and (
            not isinstance(selection_nonce, str)
            or re.fullmatch(r"[0-9a-f]{32}", selection_nonce) is None
        ):
            return JSONResponse(
                {"message": "The selected-file review request is invalid."},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        checkpoint_session_id = payload.get("checkpoint_session_id", "")
        checkpoint_collection_id = payload.get("checkpoint_collection_id", "")
        if (
            not isinstance(checkpoint_session_id, str)
            or not isinstance(checkpoint_collection_id, str)
            or bool(checkpoint_session_id) != bool(checkpoint_collection_id)
            or (
                bool(checkpoint_session_id)
                and (
                    re.fullmatch(
                        r"upload-session-[0-9a-f]{32}", checkpoint_session_id
                    )
                    is None
                    or re.fullmatch(
                        r"source-collection-[0-9a-f]{32}", checkpoint_collection_id
                    )
                    is None
                )
            )
        ):
            return JSONResponse(
                {"message": "The selected-file review request is invalid."},
                status_code=400,
                headers={"Cache-Control": "no-store"},
            )
        scanner_projection = await run_in_threadpool(
            scanner_status, bench.malware_scanner
        )
        result = evaluate_loose_file_preflight(
            selected,
            document_limit=bench.storage_policy.document_file_bytes,
            media_limit=bench.storage_policy.media_file_bytes,
            malware_scan_mode=bench.malware_scan_mode,
            scanner_ready=scanner_projection.ready,
            duplicate_token_scope=(
                f"{LEGACY_STEM}:loose-file-preflight:v1:{matter.matter_id}:{selection_nonce}"
                if selection_nonce is not None
                else None
            ),
        )
        try:
            capacity = await run_in_threadpool(
                bench.upload_preflight_capacity_projection,
                matter,
                context.principal_id,
                checkpoint_session_id=checkpoint_session_id,
                checkpoint_collection_id=checkpoint_collection_id,
            )
            result = dict(result, matter_capacity=capacity)
        except (OSError, RuntimeError):
            return JSONResponse(
                {"message": "Matter upload capacity is temporarily unavailable."},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )
        audit(
            request,
            "source.upload_preflight",
            "success",
            context=context,
            matter=matter,
            details={
                "count": result["selected_count"],
                "result_count": len(result["eligible_indexes"]),
            },
        )
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post(
        "/matters/{slug}/upload-sessions",
        dependencies=[Depends(require_csrf_header)],
    )
    async def create_upload_session(request: Request, slug: str):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        if bench.ingestion is None:
            return JSONResponse(
                {"message": "Background source processing is temporarily unavailable."},
                status_code=503,
            )
        content_length = request.headers.get("content-length", "")
        if content_length:
            try:
                if int(content_length) > 6 * 1024 * 1024:
                    raise ValueError
            except ValueError:
                return JSONResponse(
                    {"message": "The upload file list is too large."}, status_code=413
                )
        raw = await request.body()
        if len(raw) > 6 * 1024 * 1024:
            return JSONResponse(
                {"message": "The upload file list is too large."}, status_code=413
            )
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse(
                {"message": "The selected-file list could not be read."}, status_code=400
            )
        if not isinstance(payload, dict) or not isinstance(payload.get("files"), list):
            return JSONResponse(
                {"message": "Choose one or more supported files."}, status_code=400
            )
        selected = payload["files"]
        if not 1 <= len(selected) <= MAX_UPLOAD_SESSION_ITEMS:
            return JSONResponse(
                {
                    "message": (
                        f"Choose between 1 and {MAX_UPLOAD_SESSION_ITEMS:,} files "
                        "for one upload collection."
                    )
                },
                status_code=413 if len(selected) > MAX_UPLOAD_SESSION_ITEMS else 400,
            )
        prepared: list[dict[str, object]] = []
        total_bytes = 0
        try:
            for item in selected:
                if not isinstance(item, dict):
                    raise UploadProblem("The selected-file list is invalid.")
                relative_path, filename, suffix, _ = PilotStore.validate_relative_upload_path(
                    str(item.get("relative_path") or item.get("name") or "")
                )
                raw_size = item.get("size")
                if isinstance(raw_size, bool) or not isinstance(raw_size, int):
                    raise UploadProblem("Every selected source must have a valid size.")
                if raw_size <= 0:
                    raise UploadProblem("Empty files cannot be uploaded.")
                maximum = maximum_file_bytes(
                    suffix,
                    document_limit=bench.storage_policy.document_file_bytes,
                    media_limit=bench.storage_policy.media_file_bytes,
                )
                if raw_size > maximum:
                    limit_label = format_bytes(maximum)
                    raise UploadProblem(
                        f"Each {('recording' if suffix in MEDIA_TYPES else 'file')} must be "
                        f"{limit_label} or smaller.",
                        413,
                    )
                total_bytes += raw_size
                if total_bytes > bench.storage_policy.upload_session_bytes:
                    raise UploadProblem(
                        "One upload collection must total "
                        f"{format_bytes(bench.storage_policy.upload_session_bytes)} or less.",
                        413,
                    )
                media_type = canonical_media_type(suffix)
                prepared.append(
                    {
                        "display_name": filename,
                        "relative_path": relative_path,
                        "media_type": media_type,
                        "expected_size": raw_size,
                    }
                )
        except UploadProblem as exc:
            return JSONResponse({"message": str(exc)}, status_code=exc.status_code)

        intake_receipt_id = payload.get("intake_receipt_id", "")
        intake_ordinals = payload.get("intake_ordinals", [])
        if (not isinstance(intake_receipt_id, str) or not isinstance(intake_ordinals, list)
            or any(not isinstance(i, int) or isinstance(i, bool) for i in intake_ordinals)):
            return JSONResponse({"message": "The selected-file receipt binding is invalid."}, status_code=400)
        if intake_receipt_id:
            try:
                with bench.workspace._lock:
                    matching_session = IntakeReceipts(bench.workspace).validate_upload_locked(
                        matter.matter_id, context.principal_id, intake_receipt_id, intake_ordinals, prepared)
                if matching_session:
                    session, _ = bench.workspace.upload_session(matter.matter_id, context.principal_id, matching_session)
                    if ((payload.get("resume_session_id") and payload["resume_session_id"] != matching_session)
                        or (payload.get("collection_id") and payload["collection_id"] != session.collection_id)):
                        return JSONResponse({"code": "upload_resume_mismatch",
                            "message": "The saved upload no longer matches this reviewed selection."},
                            status_code=409, headers={"Cache-Control": "no-store"})
                    session, existing_items = reconcile_upload_session(matter, context.principal_id, matching_session)
                    return JSONResponse(upload_projection(matter, session, existing_items), headers={"Cache-Control": "no-store"})
            except KeyError as exc:
                raise HTTPException(404, "Selection receipt not found") from exc
            except WorkspaceProblem as exc:
                return JSONResponse({"message": str(exc)}, status_code=409)
        elif intake_ordinals:
            return JSONResponse({"message": "The selected-file receipt is missing."}, status_code=400)

        resume_session_id = str(payload.get("resume_session_id") or "")
        collection_id = str(payload.get("collection_id") or "")
        if resume_session_id and intake_receipt_id:
            try:
                IntakeReceipts(bench.workspace).adopt_upload(
                    matter.matter_id, context.principal_id, intake_receipt_id,
                    intake_ordinals, prepared, resume_session_id, collection_id=collection_id)
            except KeyError as exc:
                raise HTTPException(404, "Saved upload not found") from exc
            except IntakeUploadResumeMismatch as exc:
                return JSONResponse({"code": "upload_resume_mismatch", "message": str(exc)},
                    status_code=409, headers={"Cache-Control": "no-store"})
            except WorkspaceProblem as exc:
                return JSONResponse({"message": str(exc)}, status_code=409, headers={"Cache-Control": "no-store"})
        if resume_session_id:
            requested_manifest = tuple(
                (
                    str(item["display_name"]),
                    str(item["relative_path"]),
                    str(item["media_type"]),
                    int(item["expected_size"]),
                )
                for item in prepared
            )
            try:
                session, existing_items = bench.workspace.upload_session(
                    matter.matter_id, context.principal_id, resume_session_id
                )
                existing_manifest = tuple(
                    (
                        item.display_name,
                        item.relative_path,
                        item.media_type,
                        item.expected_size,
                    )
                    for item in existing_items
                )
            except KeyError:
                session = None
                existing_items = ()
                existing_manifest = ()
            if (
                session is None
                or session.state not in {"open", "complete", "partial"}
                or existing_manifest != requested_manifest
                or (collection_id and collection_id != session.collection_id)
            ):
                return JSONResponse(
                    {
                        "code": "upload_resume_mismatch",
                        "message": (
                            "The saved upload no longer matches this reviewed selection."
                        ),
                    },
                    status_code=409,
                    headers={"Cache-Control": "no-store"},
                )
            session, existing_items = reconcile_upload_session(
                matter, context.principal_id, resume_session_id
            )
            audit(
                request,
                "source.upload_resume",
                "success",
                context=context,
                matter=matter,
                object_type="upload_session",
                object_id=session.upload_session_id,
                details={"count": session.item_count, "state": session.state},
            )
            return JSONResponse(
                upload_projection(matter, session, existing_items), status_code=200
            )

        collection_name = str(payload.get("collection_name") or "Uploaded sources")
        try:
            session, items = bench.create_upload_session(
                matter,
                context.principal_id,
                collection_name,
                prepared,
                collection_id=collection_id,
                intake_receipt_id=intake_receipt_id,
                intake_ordinals=intake_ordinals,
            )
        except UploadProblem as exc:
            return JSONResponse({"message": str(exc)}, status_code=exc.status_code)
        except (WorkspaceProblem, KeyError) as exc:
            return JSONResponse({"message": str(exc)}, status_code=400)
        audit(
            request,
            "source.upload_session_create",
            "success",
            context=context,
            matter=matter,
            object_type="upload_session",
            object_id=session.upload_session_id,
            details={"count": session.item_count, "state": session.state},
        )
        return JSONResponse(upload_projection(matter, session, items), status_code=201)

    @app.get("/matters/{slug}/upload-sessions/{session_id}")
    def upload_session_status(
        request: Request,
        slug: str,
        session_id: str,
        compact: bool = Query(False),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            if compact:
                session = bench.workspace.upload_session_record(
                    matter.matter_id, context.principal_id, session_id
                )
                return upload_compact_projection(matter, session)
            session, items = reconcile_upload_session(
                matter, context.principal_id, session_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Upload collection not found") from exc
        return upload_projection(matter, session, items)

    def require_live_upload(request: Request):
        if not request.state.matter_delivery_allowed():
            raise HTTPException(404, "Upload item not found")

    @app.put(
        "/matters/{slug}/upload-sessions/{session_id}/items/{item_id}",
        dependencies=[Depends(require_csrf_header)],
    )
    async def upload_source_chunk(
        request: Request,
        slug: str,
        session_id: str,
        item_id: str,
        x_upload_offset: str = Header("", alias="X-Upload-Offset"),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            item = bench.workspace.upload_item(
                matter.matter_id, context.principal_id, session_id, item_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Upload item not found") from exc
        if item.state == "queued":
            session = bench.workspace.upload_session_record(
                matter.matter_id, context.principal_id, session_id
            )
            return upload_delta_projection(matter, session, item)
        if item.state not in {"pending", "uploading"}:
            return JSONResponse(
                {"message": "This upload item is not accepting more data."},
                status_code=409,
            )
        try:
            offset = int(x_upload_offset)
            if offset < 0:
                raise ValueError
        except ValueError:
            return JSONResponse(
                {"message": "The upload offset is invalid."}, status_code=400
            )
        content_length = request.headers.get("content-length", "")
        if content_length:
            try:
                if int(content_length) <= 0 or int(content_length) > MAX_UPLOAD_CHUNK_BYTES:
                    raise ValueError
            except ValueError:
                return JSONResponse(
                    {"message": "Each upload chunk must be between 1 byte and 2 MiB."},
                    status_code=413,
                )
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body) > MAX_UPLOAD_CHUNK_BYTES:
                return JSONResponse(
                    {"message": "Each upload chunk must be 2 MiB or smaller."},
                    status_code=413,
                )
        store = bench.source_store(matter)
        try:
            with store._lock:
                item = bench.workspace.upload_item(matter.matter_id, context.principal_id, session_id, item_id)
                if item.state == 'queued':
                    session = bench.workspace.upload_session_record(matter.matter_id, context.principal_id, session_id)
                    return upload_delta_projection(matter, session, item)
                if item.state not in {'pending', 'uploading'}:
                    raise UploadProblem('This upload item is not accepting more data.', 409)
                bench.ensure_upload_write_capacity()
                actual = store.resumable_size(
                    item.upload_item_id, expected_size=item.expected_size
                )
                if actual > item.received_size:
                    item = bench.workspace.set_upload_item_offset(
                        matter.matter_id,
                        context.principal_id,
                        session_id,
                        item_id,
                        item.received_size,
                        actual,
                    )
                elif actual < item.received_size:
                    raise UploadProblem(
                        "The saved upload is incomplete. Start a new upload collection.", 409
                    )
                if offset != item.received_size:
                    raise UploadProblem(
                        f"Resume this source at byte {item.received_size}.", 409
                    )
                require_live_upload(request)
                new_size = store.append_resumable_chunk(
                    item.upload_item_id,
                    offset=offset,
                    expected_size=item.expected_size,
                    chunk=bytes(body),
                )
                item = bench.workspace.set_upload_item_offset(
                    matter.matter_id,
                    context.principal_id,
                    session_id,
                    item_id,
                    item.received_size,
                    new_size,
                )
                session = bench.workspace.upload_session_record(
                    matter.matter_id, context.principal_id, session_id
                )
        except KeyError as exc:
            raise HTTPException(404, "Upload item not found") from exc
        except (UploadProblem, WorkspaceProblem) as exc:
            return JSONResponse(
                {"message": str(exc)},
                status_code=getattr(exc, "status_code", 409),
            )
        return upload_delta_projection(matter, session, item)

    @app.post(
        "/matters/{slug}/upload-sessions/{session_id}/items/{item_id}/finalize",
        dependencies=[Depends(require_csrf_header)],
    )
    def finalize_uploaded_source(
        request: Request, slug: str, session_id: str, item_id: str
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            item = bench.workspace.upload_item(
                matter.matter_id, context.principal_id, session_id, item_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Upload item not found") from exc
        if item.state == "queued":
            session = bench.workspace.upload_session_record(
                matter.matter_id, context.principal_id, session_id
            )
            return upload_delta_projection(matter, session, item)
        store = bench.source_store(matter)
        try:
            document = store.finalize_resumable_upload(
                item.upload_item_id,
                display_name=item.display_name,
                relative_path=item.relative_path,
                content_type=item.media_type,
                expected_size=item.expected_size,
                check_authority=lambda: require_live_upload(request),
            )
            media_source = is_media_type(document.media_type)
            item, _ = bench.workspace.finish_upload_item(
                matter.matter_id,
                context.principal_id,
                session_id,
                item_id,
                document.document_id,
                queue_ingestion=not media_source,
                source_version_id=document.version_id,
                media_details=(
                    {
                        "source_version_id": document.version_id,
                        "source_sha256": document.digest,
                        "byte_size": document.size,
                        "media_type": document.media_type,
                        "duration_ms": document.duration_ms,
                    }
                    if media_source
                    else None
                ),
                maximum_media_bytes=bench.storage_policy.media_file_bytes,
            )
            store.discard_resumable_upload(item.upload_item_id)
            if media_source:
                if bench.media is not None:
                    bench.media.notify()
                if document.has_video and bench.playback is not None:
                    bench.playback.ensure(matter, document)
            elif bench.ingestion is not None:
                bench.ingestion.notify()
            session = bench.workspace.upload_session_record(
                matter.matter_id, context.principal_id, session_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Upload item not found") from exc
        except UploadProblem as exc:
            try:
                store.discard_resumable_upload(item.upload_item_id)
            except Exception as cleanup_exc:
                # Detection may already have atomically moved the staged inode
                # into quarantine. Ledger finalization is independent of that
                # best-effort staging cleanup and must still become terminal.
                logging.getLogger(__name__).debug("Upload staging discard skipped (%s)", type(cleanup_exc).__name__)
            try:
                bench.workspace.fail_upload_item(
                    matter.matter_id,
                    context.principal_id,
                    session_id,
                    item_id,
                    exc.durable_reason if isinstance(exc, LoadFileUploadProblem) else str(exc),
                )
            except Exception as fail_exc:
                logging.getLogger(__name__).debug("Upload item failure ledger update skipped (%s)", type(fail_exc).__name__)
            return JSONResponse({"message": str(exc)}, status_code=exc.status_code)
        except WorkspaceProblem as exc:
            return JSONResponse({"message": str(exc)}, status_code=409)
        audit(
            request,
            "source.upload_item_queue",
            "success",
            context=context,
            matter=matter,
            object_type="upload_session",
            object_id=session_id,
            details={"count": 1, "state": "queued"},
        )
        return upload_delta_projection(matter, session, item)

    @app.post(
        "/matters/{slug}/upload-sessions/{session_id}/cancel",
        dependencies=[Depends(require_csrf_header)],
    )
    def cancel_upload_session(request: Request, slug: str, session_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            cancelled = bench.workspace.cancel_upload_session(
                matter.matter_id, context.principal_id, session_id
            )
            store = bench.source_store(matter)
            for item in cancelled:
                store.discard_resumable_upload(item.upload_item_id)
            session, items = bench.workspace.upload_session(
                matter.matter_id, context.principal_id, session_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Upload collection not found") from exc
        except WorkspaceProblem as exc:
            return JSONResponse({"message": str(exc)}, status_code=409)
        audit(
            request,
            "source.upload_session_cancel",
            "success",
            context=context,
            matter=matter,
            object_type="upload_session",
            object_id=session_id,
            details={"count": len(cancelled), "state": "cancelled"},
        )
        return upload_projection(matter, session, items)

    @app.post(
        "/matters/{slug}/uploads",
        dependencies=[Depends(require_csrf)],
    )
    def upload_sources(
        request: Request,
        slug: str,
        files: list[UploadFile] = File(...),
        collection_name: str = Form("Uploaded sources"),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
        except KeyError as exc:
            raise HTTPException(404, "Matter not found") from exc
        if not files or len(files) > MAX_FILES:
            return RedirectResponse(
                f"/matters/{slug}/setup?error="
                + quote_plus("Choose between 1 and 10 files for each upload."),
                status_code=303,
            )
        try:
            collection_name = bench.workspace._safe_text(
                collection_name, label="Collection name", maximum=160
            )
        except WorkspaceProblem as exc:
            return PlainTextResponse(str(exc), status_code=400)
        declared_bytes = sum(
            int(upload.size)
            if isinstance(upload.size, int) and not isinstance(upload.size, bool)
            else 100 * 1024 * 1024
            for upload in files
        )
        try:
            bench.ensure_direct_upload_capacity(matter, declared_bytes)
        except UploadProblem as exc:
            return PlainTextResponse(str(exc), status_code=exc.status_code)
        store = bench.source_store(matter)
        used = 0
        created: list[str] = []
        accepted: list[str] = []
        try:
            for upload in files:
                before = set(store.documents)
                document, used = store.store_stream(
                    upload.filename or "",
                    upload.content_type,
                    upload.file,
                    request_used=used,
                    retain_extraction_failure=True,
                    defer_processing=bench.background_ingestion,
                )
                if document.document_id not in before:
                    created.append(document.document_id)
                accepted.append(document.document_id)
        except UploadProblem as exc:
            for document_id in created:
                store.remove(document_id)
            return PlainTextResponse(str(exc), status_code=exc.status_code)
        finally:
            for upload in files:
                upload.file.close()
        collection = None
        if created:
            try:
                collection = bench.workspace.create_source_collection(
                    matter.matter_id,
                    collection_name,
                    "upload",
                    context.principal_id,
                )
                bench.workspace.register_source_organizations(
                    matter.matter_id,
                    collection.collection_id,
                    tuple(
                        (
                            document_id,
                            store.get(document_id).relative_path
                            or store.get(document_id).display_name,
                        )
                        for document_id in created
                    ),
                    context.principal_id,
                )
            except Exception:
                for document_id in created:
                    bench.workspace.remove_source_organization(
                        matter.matter_id, document_id
                    )
                    store.remove(document_id)
                return PlainTextResponse(
                    "The sources could not be organized. No new sources were added.",
                    status_code=503,
                )
        needs_queue = bench.background_ingestion or any(
            is_media_type(store.get(document_id).media_type) for document_id in created
        )
        if needs_queue:
            try:
                for document_id in created:
                    document = store.get(document_id)
                    if is_media_type(document.media_type):
                        bench.workspace.queue_media_job(
                            matter.matter_id,
                            document.document_id,
                            document.version_id,
                            context.principal_id,
                            source_sha256=document.digest,
                            byte_size=document.size,
                            media_type=document.media_type,
                            duration_ms=document.duration_ms,
                            maximum_byte_size=bench.storage_policy.media_file_bytes,
                        )
                    elif bench.background_ingestion:
                        bench.workspace.queue_upload(matter.matter_id, document_id)
            except Exception:
                for document_id in created:
                    bench.workspace.cancel_document_ingest_job(matter.matter_id, document_id)
                    bench.workspace.remove_media_document(matter.matter_id, document_id)
                    bench.workspace.remove_source_organization(
                        matter.matter_id, document_id
                    )
                    store.remove(document_id)
                return PlainTextResponse(
                    "The sources could not be queued. No new sources were added.",
                    status_code=503,
                )
            if bench.ingestion is not None:
                bench.ingestion.notify()
            if bench.media is not None:
                bench.media.notify()
            if bench.playback is not None:
                for document_id in created:
                    document = store.get(document_id)
                    if document.has_video:
                        bench.playback.ensure(matter, document)
        else:
            for document_id in accepted:
                bench.index_document(matter, document_id)
        path = f"/matters/{slug}/setup"
        audit(
            request,
            "source.upload",
            "success",
            matter=matter,
            details={
                "count": len(created),
                "state": "queued" if needs_queue else "ready",
            },
        )
        return RedirectResponse(
            _query_url(
                path,
                view="list",
                collection=(collection.collection_id if collection is not None else ""),
                notice=(
                    f"{len(created)} source(s) "
                    + ("queued" if needs_queue else "added")
                ),
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/sources/{token}/retry",
        dependencies=[Depends(require_csrf)],
    )
    def retry_source(request: Request, slug: str, token: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            bench.retry_document(matter, token, context.principal_id)
        except KeyError as exc:
            raise HTTPException(404, "Source not found") from exc
        except UploadProblem as exc:
            return PlainTextResponse(str(exc), status_code=exc.status_code)
        audit(
            request,
            "source.retry",
            "success",
            matter=matter,
            details={"state": "queued" if bench.background_ingestion else "ready"},
        )
        return RedirectResponse(
            f"/matters/{slug}?notice=" + quote_plus("Processing retried"), status_code=303
        )

    @app.post(
        "/matters/{slug}/sources/{token}/recording-check",
        dependencies=[Depends(require_csrf)],
    )
    async def decide_recording_check(request: Request, slug: str, token: str):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        form = await request.form()
        action = str(form.get("action") or "")
        inspection_id = str(form.get("inspection_id") or "")
        if action not in {"retry", "continue"}:
            return PlainTextResponse("Choose a recording action.", status_code=400)

        def verify_and_decide() -> None:
            store = bench.source_store(matter)
            with store.mutation_guard():
                document = store.get_by_action_token(token)
                decision_args = (
                    matter.matter_id, document.document_id, document.version_id,
                    context.principal_id, inspection_id,
                )
                try:
                    bench.workspace.validate_media_preflight_decision(
                        *decision_args, retry=action == "retry"
                    )
                    store.source_path(document.document_id, verify_digest=True)
                    bench.workspace.decide_media_preflight(
                        *decision_args, retry=action == "retry",
                        request_id=getattr(request.state, "request_id", f"request-{uuid.uuid4().hex}"),
                        session_id=context.session.session_id if context.session is not None else None,
                    )
                except KeyError as exc:
                    raise HTTPException(
                        409, "This recording check changed. Reload the source to see its current state."
                    ) from exc

        if matter.matter_id in recording_decisions_pending:
            return PlainTextResponse(
                "Another recording decision is being checked in this matter. Try again shortly.",
                status_code=409,
            )
        if len(recording_decisions_pending) >= recording_decision_limit:
            return PlainTextResponse(
                "Recording checks are busy. Try again shortly.", status_code=503,
                headers={"Retry-After": "3"},
            )
        recording_decisions_pending.add(matter.matter_id)
        try:
            await anyio.to_thread.run_sync(
                verify_and_decide, limiter=recording_decision_capacity
            )
        except KeyError as exc:
            raise HTTPException(404, "Source not found") from exc
        except UploadProblem as exc:
            return PlainTextResponse(str(exc), status_code=exc.status_code)
        except ValueError:
            return PlainTextResponse("Check the recording again before transcription.", status_code=409)
        except (sqlite3.Error, OSError):
            return PlainTextResponse("The recording decision could not be saved. Try again.", status_code=503)
        finally:
            recording_decisions_pending.discard(matter.matter_id)
        if bench.media is not None:
            bench.media.notify()
        return RedirectResponse(f"/matters/{slug}/sources/{token}", status_code=303)

    @app.post(
        "/matters/{slug}/sources/{token}/remove",
        dependencies=[Depends(require_csrf)],
    )
    def remove_source(slug: str, token: str, request: Request):
        if request.client is None or request.client.host not in {"127.0.0.1", "::1", "testclient"}:
            raise HTTPException(403, "This development action is available only on localhost.")
        try:
            matter = authorized_matter(request, slug)
            bench.remove_document(matter, token)
        except KeyError as exc:
            raise HTTPException(404, "Source not found") from exc
        except UploadProblem as exc:
            return PlainTextResponse(str(exc), status_code=exc.status_code)
        except RuntimeError as exc:
            raise HTTPException(503, "The source could not be removed safely. Try again.") from exc
        audit(
            request,
            "source.remove",
            "success",
            matter=matter,
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/setup", view="list", notice="Source removed"
            ),
            status_code=303,
        )

    return read_intake_json, upload_sources

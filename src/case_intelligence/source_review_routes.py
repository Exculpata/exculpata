"""Source review routes for the local review workspace."""
from __future__ import annotations

import json
import math
import os
import re
import stat
import uuid
from typing import Iterator
from urllib.parse import parse_qs, urlencode, urlparse
from fastapi import Depends, Form, Header, HTTPException, Query, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from .compat_env import response_headers
from .source_find import MAX_FIND_CHARS, find_in_source
from .media_evidence import (
    export_media_summary, export_transcript, transcript_speaker_labels, transcript_processing_notices,
)
from .evidence_contracts import format_timestamp
from .source_admission import is_stored_load_file
from . import transcript_search
from .container_evidence import ARCHIVE_MEDIA_TYPES
from .artifact_inspection import supports_inspection
from .upload_contracts import EMAIL_MEDIA_TYPES, MOBILE_MEDIA_TYPES, UploadProblem, is_media_type
from .store_records import WorkspaceProblem
from .export_rendering import safe_file_stem


def install_source_review_routes(
    app, *, _media_summary_failure_view, _query_url, _source_coverage, _source_review_return_href,
    audit, auth_context, authorized_matter, base_context, bench, refresh_context_authority,
    render_clip, clip_response,
    require_csrf, require_csrf_header, require_matter_response_lease, response_lease_matter,
    source_browser_projection, source_catalog_href, templates, transfer_matter_response_lease,
):
    @app.post(
        "/matters/{slug}/sources/bulk",
        dependencies=[Depends(require_csrf)],
    )
    def organize_sources(
        request: Request,
        slug: str,
        selected: list[str] = Form(default=[]),
        action: str = Form(..., max_length=40),
        collection_id: str = Form("", max_length=80),
        source_set_id: str = Form("", max_length=80),
        source_set_name: str = Form("", max_length=160),
        return_query: str = Form("", max_length=8192),
    ):
        context = auth_context(request)
        # Only listed Sources filters return to this same matter's fixed route.
        # No caller-selected redirect target or free-form query is forwarded.
        try:
            parsed_return = parse_qs(return_query, max_num_fields=16)
        except ValueError as exc:
            raise HTTPException(400, "Return to Sources and try again.") from exc
        return_filters = {key: values[0] for key, values in parsed_return.items()
            if key in {"q", "status", "kind", "review", "collection", "source_set",
                "folder", "same_content", "matching_only", "sort", "page_size", "page"}}
        try:
            matter = authorized_matter(request, slug)
            if not 1 <= len(selected) <= 100:
                raise WorkspaceProblem("Select between 1 and 100 sources on this page.")
            store = bench.source_store(matter)
            documents = tuple(
                store.get_by_action_token(token).document_id
                for token in dict.fromkeys(selected)
            )
            if action in {"unreviewed", "reviewed", "flagged"}:
                changed = bench.workspace.update_source_review_state(
                    matter.matter_id, documents, action, context.principal_id
                )
                notice = f"{changed} source(s) marked {action}"
                audit_state = action
            elif action == "move":
                changed = bench.workspace.move_sources_to_collection(
                    matter.matter_id,
                    documents,
                    collection_id,
                    context.principal_id,
                )
                notice = f"{changed} source(s) moved"
                audit_state = "completed"
            elif action == "create_set":
                source_set_record = bench.workspace.create_source_set(
                    matter.matter_id,
                    source_set_name,
                    documents,
                    context.principal_id,
                )
                changed = source_set_record.source_count
                notice = f"Source set “{source_set_record.name}” created"
                audit_state = "completed"
            elif action == "add_to_set":
                changed = bench.workspace.add_sources_to_set(
                    matter.matter_id,
                    source_set_id,
                    documents,
                    context.principal_id,
                )
                notice = f"{changed} new source(s) added to the set"
                audit_state = "completed"
            else:
                raise WorkspaceProblem("Choose a valid source action.")
        except KeyError as exc:
            raise HTTPException(404, "Source or source group not found") from exc
        except (WorkspaceProblem, UploadProblem) as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/setup", view="list", **return_filters, error=str(exc)),
                status_code=303,
            )
        audit(
            request,
            "source.bulk_organize",
            "success",
            context=context,
            matter=matter,
            details={"count": changed, "state": audit_state},
        )
        return RedirectResponse(
            _query_url(f"/matters/{slug}/setup", view="list", **return_filters, notice=notice),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/collections/{collection_id}/rename",
        dependencies=[Depends(require_csrf)],
    )
    def rename_source_collection(
        request: Request,
        slug: str,
        collection_id: str,
        name: str = Form(..., max_length=160),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            collection = bench.workspace.rename_source_collection(
                matter.matter_id, collection_id, name, context.principal_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Source collection not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/setup", error=str(exc)), status_code=303
            )
        audit(
            request,
            "source.collection_rename",
            "success",
            context=context,
            matter=matter,
            object_type="source_collection",
            object_id=collection.collection_id,
            details={"count": collection.source_count},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/setup",
                collection=collection.collection_id,
                view="list",
                notice="Collection renamed",
            ),
            status_code=303,
        )

    @app.get("/matters/{slug}/sources/{token}", response_class=HTMLResponse)
    def review_source(
        request: Request,
        slug: str,
        token: str,
        browse: str = Query("", max_length=8192),
        unit: int | None = Query(None, ge=1, le=100_000),
        start_ms: int = Query(0, ge=0, le=43_202_000),
        segment: str = Query("", max_length=100),
        q: str = Query("", max_length=240),
        attachment: str = Query("", max_length=240),
        attachment_part: int = Query(0, ge=0, le=1000),
        speaker: str = Query("", max_length=100),
        speaker_review: str = Query("", max_length=100),
        flag: str = Query("", pattern="^(|low|overlap|edited)$"),
        page: int = Query(1, ge=1, le=100_000),
        notice: str = Query("", max_length=240),
        error: str = Query("", max_length=240),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None)
                == matter.matter_id
            )
            document = bench.source_store(matter).get_by_action_token(token)
            source_sequence = source_browser_projection(
                matter, document.document_id, browse,
                _source_review_return_href(slug, request.query_params.get("entity_return_to", "")),
                reader_state=dict(unit=unit, start_ms=start_ms, segment=segment, q=q, speaker=speaker,
                                  speaker_review=speaker_review, flag=flag,
                                  page=page if page > 1 else None),
            )
            if is_media_type(document.media_type):
                with bench.source_store(matter).mutation_guard(), bench.workspace._lock:
                    media = bench.media_review(
                        matter,
                        token,
                        start_ms=start_ms,
                        focus_segment_id=segment,
                    )
                    source_note_basis = bench.source_note_basis(media.document)
                speaker_labels = transcript_speaker_labels(media.segments)
                query_key = " ".join(q.split()).casefold()
                selected = tuple(
                    item
                    for item in media.segments
                    if (
                        not query_key
                        or query_key in item.current_text.casefold()
                        or query_key
                        in speaker_labels.get(
                            item.speaker_cluster, item.speaker_display_name
                        ).casefold()
                    )
                    and (not speaker or item.speaker_cluster == speaker)
                    and (
                        not flag
                        or (flag == "low" and item.low_confidence)
                        or (flag == "overlap" and item.overlap)
                        or (flag == "edited" and item.current_revision)
                    )
                )
                page_size = 200
                if unit is not None and not any((q, speaker, flag)):
                    target = next(
                        (index for index, item in enumerate(selected) if item.ordinal == unit),
                        None,
                    )
                    if target is not None:
                        page = target // page_size + 1
                elif start_ms and not any((q, speaker, flag)):
                    target = next(
                        (
                            index
                            for index, item in enumerate(selected)
                            if item.start_ms <= start_ms < item.end_ms
                        ),
                        None,
                    )
                    if target is not None:
                        page = target // page_size + 1
                total_pages = max(math.ceil(len(selected) / page_size), 1)
                page = min(page, total_pages)
                offset = (page - 1) * page_size
                page_segments = selected[offset : offset + page_size]
                focused_speaker = (
                    speaker_review
                    if any(
                        item.speaker_cluster == speaker_review
                        for item in media.speakers
                    )
                    else ""
                )
                if not administrator_override:
                    bench.workspace.record_matter_activity(
                        matter.matter_id,
                        context.principal_id,
                        "source",
                        document.document_id,
                        locator=media.start_ms,
                    )
                audit(
                    request,
                    "source.media_review_open",
                    "success",
                    matter=matter,
                    object_type="source",
                    object_id=document.document_id,
                )
                return templates.TemplateResponse(
                    request=request,
                    name="workbench_media_review.html",
                    context={
                        **base_context(request, matter),
                        "matter": matter,
                        "media": media,
                        "segments": page_segments,
                        "segment_total": len(selected),
                        "segment_first": offset + 1 if selected else 0,
                        "segment_last": offset + len(page_segments),
                        "segment_page": page,
                        "segment_pages": total_pages,
                        "transcript_query": q,
                        "transcript_speaker": speaker,
                        "speaker_review": focused_speaker,
                        "speaker_labels": speaker_labels,
                        "transcript_flag": flag,
                        "summary_failure": _media_summary_failure_view(media.summary),
                        "transcript_notices": transcript_processing_notices(media.transcript),
                        "search_pending": transcript_search.search_pending(bench, media.document, media.segments),
                        "search_pending_notice": transcript_search.PENDING_NOTICE,
                        "source_sequence": source_sequence,
                        "source_note_request_key": getattr(request.state, "source_note_request_key", uuid.uuid4().hex),
                        "source_note_draft": getattr(request.state, "source_note_draft", ""),
                        "source_note_basis": source_note_basis,
                        "format_timestamp": format_timestamp,
                        "notice": notice,
                        "error": error,
                    },
                )
            with bench.source_store(matter).mutation_guard(), bench.workspace._lock:
                source = bench.source_review(matter, token, unit_number=unit or 1)
                source_note_basis = bench.source_note_basis(source.document)
                from .workbench_search import resolve_email_attachment_for_review
                email_attachment = resolve_email_attachment_for_review(
                    bench, matter, source.document, attachment, attachment_part
                )
            if not administrator_override:
                bench.workspace.record_matter_activity(
                    matter.matter_id,
                    context.principal_id,
                    "source",
                    document.document_id,
                    locator=source.unit_index,
                )
        except (KeyError, StopIteration) as exc:
            raise HTTPException(404, "Source not found") from exc
        except WorkspaceProblem as exc:
            raise HTTPException(400, str(exc)) from exc
        audit(
            request,
            "source.review_open",
            "success",
            matter=matter,
        )
        return templates.TemplateResponse(
            request=request,
            name="workbench_source_review.html",
            context={
                **base_context(request, matter),
                "matter": matter,
                "source": source,
                "email_attachment": email_attachment,
                "can_inspect": supports_inspection(source.document),
                "entity_support_token": (
                    bench._citation(matter, bench._candidate(matter, source.document, source.unit, source.unit_index)).support_token
                    if source.unit and source.document.state == "ready" else ""
                ),
                "source_coverage_notice": (
                    str(_source_coverage(bench.workspace.matter_readiness(matter.matter_id))["notice"])
                    if source.document.media_type in EMAIL_MEDIA_TYPES or source.document.media_type == "application/pdf" else ""
                ),
                "source_sequence": source_sequence,
                "source_find": find_in_source(source.document, q) if q else None,
                "find_query": " ".join(q.split())[:MAX_FIND_CHARS],
                "source_note_request_key": getattr(request.state, "source_note_request_key", uuid.uuid4().hex),
                "source_note_draft": getattr(request.state, "source_note_draft", ""),
                "source_note_basis": source_note_basis,
                "notice": notice,
                "error": error,
            },
        )

    @app.post("/matters/{slug}/sources/{token}/notes",
              dependencies=[Depends(require_csrf), Depends(require_matter_response_lease)])
    def create_source_note(
        request: Request, slug: str, token: str,
        body: str = Form(..., max_length=20_000),
        source_version_id: str = Form(..., max_length=160),
        source_basis: str = Form(..., max_length=64),
        request_key: str = Form(..., max_length=80),
        unit: int = Form(1, ge=1, le=100_000),
        start_ms: int = Form(0, ge=0, le=43_200_000),
        return_to: str = Form("", max_length=8192),
    ):
        def finish(response):
            response.headers["Cache-Control"] = "no-store"
            return transfer_matter_response_lease(request, response)

        context = auth_context(request)
        wants_json = "application/json" in request.headers.get("accept", "")
        return_path = _source_review_return_href(slug, return_to)
        fallback = _query_url(f"/matters/{slug}/sources/{token}", unit=unit, start_ms=start_ms)
        try:
            matter = authorized_matter(request, slug)
            with bench.source_store(matter).mutation_guard(), bench.workspace._lock:
                refresh_context_authority(request, slug, context, False)
                item, created = bench.save_source_note(
                    matter, context.principal_id, token, source_version_id=source_version_id,
                    source_basis=source_basis, body=body, request_key=request_key,
                    unit_number=unit, start_ms=start_ms,
                )
        except KeyError as exc:
            raise HTTPException(404, "Source not found") from exc
        except WorkspaceProblem as exc:
            if wants_json:
                return finish(JSONResponse({"message": str(exc)}, status_code=409))
            # Render the reader with the submitted draft intact; do not put
            # human notes in redirect URLs or silently discard failed saves.
            request.state.source_note_draft = body
            request.state.source_note_request_key = request_key
            recovery_query = urlparse(return_path or fallback).query
            query = parse_qs(recovery_query)
            page_value = query.get("page", ["1"])[0]
            recovery_page = min(max(int(page_value), 1), 100_000) if re.fullmatch(r"[0-9]{1,6}", page_value) else 1
            # The response contains a reader, so its links/forms must point at
            # that reader rather than at the POST-only save endpoint.
            recovery_request = Request({**request.scope,
                "path": f"/matters/{slug}/sources/{token}",
                "query_string": recovery_query.encode("utf-8")})
            response = review_source(recovery_request, slug, token,
                browse=query.get("browse", [""])[0], unit=unit, start_ms=start_ms,
                segment=query.get("segment", [""])[0], q=query.get("q", [""])[0],
                speaker=query.get("speaker", [""])[0], speaker_review=query.get("speaker_review", [""])[0],
                flag=query.get("flag", [""])[0],
                page=recovery_page,
                notice="", error=str(exc))
            response.status_code = 409
            return finish(response)
        audit(request, "notebook.item_create", "success", context=context, matter=matter,
              object_type="notebook_item", object_id=item.item_id,
              details={"created": created, "state": item.status})
        notice = "Your note was saved to case notes for review." if created else "This note was already saved to case notes."
        if wants_json:
            return finish(JSONResponse({"message": notice, "created": created,
                                        "item_id": item.item_id, "status": item.status}))
        parsed = urlparse(return_path or fallback)
        query = parse_qs(parsed.query, keep_blank_values=True)
        query.pop("error", None)
        query["notice"] = [notice]
        return finish(RedirectResponse(parsed._replace(query=urlencode(query, doseq=True)).geturl(), status_code=303))

    @app.get("/matters/{slug}/sources/{token}/media-status")
    def media_status(request: Request, slug: str, token: str):
        try:
            matter = authorized_matter(request, slug)
            document = bench.source_store(matter).get_by_action_token(token)
            if not is_media_type(document.media_type):
                raise KeyError(token)
            job = bench.workspace.media_job(
                matter.matter_id, document.document_id, document.version_id
            )
            transcript = bench.workspace.media_transcript(
                matter.matter_id, document.document_id, document.version_id
            )
            summary = (
                bench.workspace.media_summary(
                    matter.matter_id, document.document_id, document.version_id
                )
                if transcript is not None
                else None
            )
        except KeyError as exc:
            raise HTTPException(404, "Media source not found") from exc
        return JSONResponse(
            {
                "state": job.display_state if job is not None else "unavailable",
                "stage": job.stage if job is not None else "Not queued",
                "progress": job.progress if job is not None else 0,
                "message": job.message if job is not None else "",
                "ready": document.state == "ready",
                "playback_state": document.playback_state or "unknown",
                "playback_message": document.playback_message,
                "playback_ready": document.playback_state in {"original", "ready"},
                "playback_compatible_copy": document.playback_state == "ready",
                "summary_state": summary.state if summary is not None else "not_created",
                "review_url": f"/matters/{matter.slug}/sources/{token}",
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post(
        "/matters/{slug}/sources/{token}/resume",
        dependencies=[Depends(require_csrf_header)],
        include_in_schema=False,
    )
    async def save_media_resume(request: Request, slug: str, token: str):
        context = auth_context(request)
        try:
            payload = await request.json()
            position_ms = payload.get("position_ms")
            if (
                isinstance(position_ms, bool)
                or not isinstance(position_ms, int)
                or not 0 <= position_ms <= 43_200_000
            ):
                raise ValueError("invalid resume position")
            matter = authorized_matter(request, slug)
            document = bench.source_store(matter).get_by_action_token(token)
            if not is_media_type(document.media_type):
                raise KeyError(token)
            bounded = min(position_ms, max(document.duration_ms - 1, 0))
            activity = bench.workspace.record_matter_activity(
                matter.matter_id,
                context.principal_id,
                "source",
                document.document_id,
                locator=bounded,
            )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(400, "Choose a valid playback position") from exc
        except KeyError as exc:
            raise HTTPException(404, "Media source not found") from exc
        return JSONResponse(
            {"saved": True, "position_ms": activity.locator},
            headers={"Cache-Control": "no-store"},
        )

    @app.post(
        "/matters/{slug}/sources/{token}/playback/retry",
        dependencies=[Depends(require_csrf)],
    )
    def retry_browser_playback(request: Request, slug: str, token: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            document = bench.source_store(matter).get_by_action_token(token)
            if not document.has_video or bench.playback is None:
                raise KeyError(token)
            document = bench.playback.ensure(matter, document, retry=True)
        except KeyError as exc:
            raise HTTPException(404, "Video source not found") from exc
        audit(
            request,
            "source.playback_retry",
            "success",
            context=context,
            matter=matter,
            object_type="source",
            object_id=document.document_id,
            details={"state": document.playback_state},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/sources/{token}",
                notice="Browser playback preparation queued",
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/sources/{token}/summary",
        dependencies=[Depends(require_csrf)],
    )
    def request_media_summary(request: Request, slug: str, token: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            document = bench.source_store(matter).get_by_action_token(token)
            if not is_media_type(document.media_type):
                raise KeyError(token)
            summary = bench.workspace.queue_media_summary(
                matter.matter_id,
                document.document_id,
                document.version_id,
                context.principal_id,
            )
            bench.media.notify()
        except KeyError as exc:
            raise HTTPException(404, "Media transcript not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/sources/{token}", error=str(exc)),
                status_code=303,
            )
        audit(
            request,
            "transcript.summary_request",
            "success",
            context=context,
            matter=matter,
            object_type="transcript_summary",
            object_id=summary.transcript_id,
            details={"state": summary.state},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/sources/{token}",
                notice="Transcript overview queued",
            ),
            status_code=303,
        )

    @app.post("/matters/{slug}/sources/{token}/search-refresh", dependencies=[Depends(require_csrf)])
    def refresh_transcript_search(request: Request, slug: str, token: str):
        try:
            matter = authorized_matter(request, slug)
            store = bench.source_store(matter)
            with store.mutation_guard():
                document = store.get_by_action_token(token)
                if not is_media_type(document.media_type):
                    raise KeyError(token)
                refreshed = bench.refresh_media_projection(matter, document)
        except KeyError as exc:
            raise HTTPException(404, "Media transcript not found") from exc
        audit(request, "transcript.search_refresh", "success" if refreshed else "failure",
              matter=matter, object_type="source", object_id=document.document_id)
        return RedirectResponse(_query_url(f"/matters/{slug}/sources/{token}",
            notice="Transcript search refreshed" if refreshed else transcript_search.PENDING_NOTICE), status_code=303)

    @app.post(
        "/matters/{slug}/sources/{token}/segments/{segment_id}",
        dependencies=[Depends(require_csrf)],
    )
    def revise_media_segment(
        request: Request,
        slug: str,
        token: str,
        segment_id: str,
        expected_revision: int = Form(..., ge=0),
        text: str = Form(..., max_length=20_000),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            store = bench.source_store(matter)
            with store.mutation_guard():
                document = store.get_by_action_token(token)
                if not is_media_type(document.media_type):
                    raise KeyError(token)
                segment = bench.workspace.revise_transcript_segment(
                    matter.matter_id,
                    document.document_id,
                    document.version_id,
                    segment_id,
                    expected_revision=expected_revision,
                    text=text,
                    actor_id=context.principal_id,
                )
                search_refreshed = bench.refresh_media_projection(matter, document)
            if bench.media is not None:
                bench.media.notify()
        except KeyError as exc:
            raise HTTPException(404, "Transcript passage not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(
                    f"/matters/{slug}/sources/{token}",
                    error=str(exc),
                ),
                status_code=303,
            )
        audit(
            request,
            "transcript.segment_edit",
            "success",
            context=context,
            matter=matter,
            object_type="transcript_segment",
            object_id=segment.segment_id,
            details={"state": "reviewed"},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/sources/{token}",
                start_ms=str(segment.start_ms),
                segment=segment.segment_id,
                notice=transcript_search.saved_notice("Transcript correction", search_refreshed),
            )
            + f"#segment-{segment.ordinal}",
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/sources/{token}/speakers",
        dependencies=[Depends(require_csrf)],
    )
    def revise_media_speaker(
        request: Request,
        slug: str,
        token: str,
        speaker_cluster: str = Form(..., max_length=100),
        expected_revision: int = Form(..., ge=0),
        display_name: str = Form(..., max_length=120),
        identity_state: str = Form(..., pattern="^(cluster|confirmed)$"),
        return_start_ms: int = Form(0, ge=0, le=43_200_000),
        return_page: int = Form(1, ge=1, le=100_000),
        return_q: str = Form("", max_length=240),
        return_speaker: str = Form("", max_length=100),
        return_flag: str = Form("", pattern="^(|low|overlap|edited)$"),
        return_segment: str = Form("", max_length=100),
    ):
        context = auth_context(request)
        wants_json = "application/json" in request.headers.get("accept", "")
        try:
            matter = authorized_matter(request, slug)
            store = bench.source_store(matter)
            with store.mutation_guard():
                document = store.get_by_action_token(token)
                if not is_media_type(document.media_type):
                    raise KeyError(token)
                mapping = bench.workspace.revise_speaker_mapping(
                    matter.matter_id,
                    document.document_id,
                    document.version_id,
                    speaker_cluster,
                    expected_revision=expected_revision,
                    display_name=display_name,
                    identity_state=identity_state,
                    actor_id=context.principal_id,
                )
                search_refreshed = bench.refresh_media_projection(matter, document)
                speaker_summary = bench.workspace.media_summary(
                    matter.matter_id, document.document_id, document.version_id
                )
            if bench.media is not None:
                bench.media.notify()
        except KeyError as exc:
            raise HTTPException(404, "Speaker label not found") from exc
        except WorkspaceProblem as exc:
            if wants_json:
                return JSONResponse({"message": str(exc)}, status_code=409)
            return RedirectResponse(
                _query_url(
                    f"/matters/{slug}/sources/{token}",
                    start_ms=str(return_start_ms),
                    page=str(return_page),
                    q=return_q,
                    speaker=return_speaker,
                    speaker_review=speaker_cluster,
                    flag=return_flag,
                    segment=return_segment,
                    error=str(exc),
                )
                + "#speaker-review",
                status_code=303,
            )
        audit(
            request,
            "transcript.speaker_review",
            "success",
            context=context,
            matter=matter,
            object_type="speaker_mapping",
            object_id=mapping.speaker_cluster,
            details={"state": "confirmed" if identity_state == "confirmed" else "review"},
        )
        if wants_json:
            return JSONResponse(
                {
                    "speaker_cluster": mapping.speaker_cluster,
                    "display_name": mapping.display_name,
                    "identity_state": mapping.identity_state,
                    "revision": mapping.revision,
                    "segment_count": mapping.segment_count,
                    "message": "Speaker label saved across this transcript." if search_refreshed
                        else transcript_search.saved_notice("Speaker label", False),
                    "overview_refreshing": bool(
                        speaker_summary is not None
                        and speaker_summary.state in {"queued", "running", "stale"}
                    ),
                }
            )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/sources/{token}",
                start_ms=str(return_start_ms),
                page=str(return_page),
                q=return_q,
                speaker=return_speaker,
                speaker_review=mapping.speaker_cluster,
                flag=return_flag,
                segment=return_segment,
                notice=transcript_search.saved_notice("Speaker label", search_refreshed),
            )
            + "#speaker-review",
            status_code=303,
        )

    @app.get(
        "/matters/{slug}/sources/{token}/summary-export",
        dependencies=[Depends(require_matter_response_lease)],
    )
    def download_media_summary(
        request: Request,
        slug: str,
        token: str,
        format_name: str = Query("docx", alias="format", pattern="^(docx|markdown)$"),
    ):
        context = auth_context(request)
        try:
            matter = response_lease_matter(request, slug)
            document = bench.source_store(matter).get_by_action_token(token)
            if not is_media_type(document.media_type):
                raise KeyError(token)
            summary = bench.workspace.media_summary(
                matter.matter_id, document.document_id, document.version_id
            )
            if summary is None:
                raise KeyError(token)
            segments = bench.workspace.transcript_segments(
                matter.matter_id, document.document_id, document.version_id
            )
            artifact = export_media_summary(
                document.display_name, summary, segments, format_name
            )
        except KeyError as exc:
            raise HTTPException(404, "Transcript overview not found") from exc
        except ValueError as exc:
            raise HTTPException(
                409, "Transcript overview is not ready for export"
            ) from exc
        filename = (
            safe_file_stem(
                f"{document.display_name}-transcript-overview",
                "transcript-overview",
            )
            + artifact.suffix
        )
        audit(
            request,
            "work_product.export",
            "success",
            context=context,
            matter=matter,
            object_type="transcript_summary",
            object_id=summary.transcript_id,
            details={"kind": "transcript_summary", "format": format_name},
        )
        return transfer_matter_response_lease(
            request,
            Response(
                content=artifact.body,
                media_type=artifact.media_type,
                headers={
                    "Content-Disposition": f'attachment; filename="{filename}"',
                    **response_headers("Export", "work-product"),
                    "Cache-Control": "no-store",
                },
            ),
        )

    @app.get(
        "/matters/{slug}/sources/{token}/transcript-export",
        dependencies=[Depends(require_matter_response_lease)],
    )
    def download_media_transcript(
        request: Request,
        slug: str,
        token: str,
        format_name: str = Query("docx", alias="format", pattern="^(docx|txt|markdown|srt|vtt|csv|json)$"),
    ):
        context = auth_context(request)
        try:
            matter = response_lease_matter(request, slug)
            document = bench.source_store(matter).get_by_action_token(token)
            if not is_media_type(document.media_type):
                raise KeyError(token)
            segments = bench.workspace.transcript_segments(
                matter.matter_id, document.document_id, document.version_id
            )
            transcript = bench.workspace.media_transcript(
                matter.matter_id, document.document_id, document.version_id
            )
            artifact = export_transcript(
                document.display_name, segments, format_name,
                notices=transcript_processing_notices(transcript),
            )
        except KeyError as exc:
            raise HTTPException(404, "Transcript not found") from exc
        except ValueError as exc:
            raise HTTPException(409, "Transcript is not ready for export") from exc
        filename = (
            safe_file_stem(
                f"{document.display_name}-transcript", "transcript"
            )
            + artifact.suffix
        )
        audit(
            request,
            "transcript.export",
            "success",
            context=context,
            matter=matter,
            object_type="transcript",
            object_id=document.document_id,
            details={"format": format_name},
        )
        return transfer_matter_response_lease(
            request,
            Response(
                content=artifact.body,
                media_type=artifact.media_type,
                headers={
                    "Content-Disposition": f'attachment; filename="{filename}"',
                    **response_headers("Export", "work-product"),
                    "Cache-Control": "no-store",
                },
            ),
        )

    @app.post(
        "/matters/{slug}/sources/{token}/clips",
        dependencies=[Depends(require_csrf)],
    )
    def create_media_clip(
        request: Request,
        slug: str,
        token: str,
        title: str = Form(..., max_length=160),
        start_ms: int = Form(..., ge=0, le=43_200_000),
        end_ms: int = Form(..., ge=1, le=43_200_000),
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            document = bench.source_store(matter).get_by_action_token(token)
            if not is_media_type(document.media_type):
                raise KeyError(token)
            clip = bench.workspace.create_media_clip(
                matter.matter_id,
                document.document_id,
                document.version_id,
                title=title,
                start_ms=start_ms,
                end_ms=end_ms,
                actor_id=context.principal_id,
            )
        except KeyError as exc:
            raise HTTPException(404, "Media source not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/sources/{token}", error=str(exc)),
                status_code=303,
            )
        audit(
            request,
            "media.clip_create",
            "success",
            context=context,
            matter=matter,
            object_type="media_clip",
            object_id=clip.clip_id,
            details={"created": True},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/sources/{token}",
                start_ms=str(start_ms),
                notice="Clip saved as exportable work product",
            )
            + "#media-clips",
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/sources/{token}/clips/{clip_id}/delete",
        dependencies=[Depends(require_csrf)],
    )
    def delete_media_clip(
        request: Request, slug: str, token: str, clip_id: str
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            document = bench.source_store(matter).get_by_action_token(token)
            clip = bench.workspace.media_clip(matter.matter_id, clip_id)
            if clip.document_id != document.document_id or clip.source_version_id != document.version_id:
                raise KeyError(clip_id)
            bench.workspace.delete_media_clip(
                matter.matter_id, clip_id, context.principal_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Media clip not found") from exc
        audit(
            request,
            "media.clip_delete",
            "success",
            context=context,
            matter=matter,
            object_type="media_clip",
            object_id=clip_id,
            details={"state": "deleted"},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/sources/{token}", notice="Clip deleted"
            )
            + "#media-clips",
            status_code=303,
        )

    @app.get("/matters/{slug}/sources/{token}/clips/{clip_id}/download")
    def download_media_clip(
        request: Request, slug: str, token: str, clip_id: str
    ):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            administrator_override = (
                getattr(request.state, "administrator_matter_override", None) == matter.matter_id
            )
            directory = bench.begin_media_clip_export(matter)
            request.state.media_clip_response_lease = (matter.matter_id, directory)
            store = bench.source_store(matter)
            with store.mutation_guard():
                document = store.get_by_action_token(token)
                clip = bench.workspace.media_clip(matter.matter_id, clip_id)
                if (
                    not is_media_type(document.media_type)
                    or clip.document_id != document.document_id
                    or clip.source_version_id != document.version_id
                ):
                    raise KeyError(clip_id)
                source = store.source_path(document.document_id)
                suffix = ".mp4" if document.has_video else ".wav"
                output = directory / f"clip-{clip.clip_id[-12:]}{suffix}"
                render_clip(
                    source, clip, has_video=document.has_video, output=output
                )
        except KeyError as exc:
            raise HTTPException(404, "Media clip not found") from exc
        except (RuntimeError, ValueError, WorkspaceProblem) as exc:
            raise HTTPException(503, "The clip could not be rendered. Try again.") from exc

        response = clip_response(
            output,
            media_type="video/mp4" if document.has_video else "audio/wav",
            filename=f"media-clip-{clip.clip_id[-12:]}{suffix}",
            headers={
                **response_headers("Export", "work-product"),
                "Cache-Control": "no-store",
            },
        )
        # Recheck live authority after rendering and response construction, at
        # the last practical boundary before returning the admitted download.
        with bench.workspace._lock:
            refresh_context_authority(request, slug, context, administrator_override)
            audit(
                request,
                "media.clip_export",
                "success",
                context=context,
                matter=matter,
                object_type="media_clip",
                object_id=clip.clip_id,
                details={"format": "mp4" if document.has_video else "wav"},
            )
            return response

    @app.post(
        "/matters/{slug}/sources/{token}/review-state",
        dependencies=[Depends(require_csrf)],
    )
    def update_source_review_state(
        request: Request,
        slug: str,
        token: str,
        state: str = Form(..., max_length=20),
        browse: str = Query("", max_length=8192),
    ):
        origin = _source_review_return_href(slug, request.query_params.get("entity_return_to", ""))
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            document = bench.source_store(matter).get_by_action_token(token)
            bench.workspace.update_source_review_state(
                matter.matter_id,
                (document.document_id,),
                state,
                context.principal_id,
            )
        except KeyError as exc:
            raise HTTPException(404, "Source not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(
                    f"/matters/{slug}/sources/{token}", error=str(exc), browse=browse,
                    entity_return_to=origin
                ),
                status_code=303,
            )
        audit(
            request,
            "source.review_state",
            "success",
            context=context,
            matter=matter,
            details={"count": 1, "state": state},
        )
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}/sources/{token}",
                notice=f"Source marked {state}", browse=browse,
                entity_return_to=origin,
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/sources/{token}/review-next",
        dependencies=[Depends(require_csrf)],
    )
    def review_source_and_continue(request: Request, slug: str, token: str,
                                   browse: str = Query("", max_length=8192)):
        context = auth_context(request)
        origin = _source_review_return_href(slug, request.query_params.get("entity_return_to", ""))
        try:
            matter = authorized_matter(request, slug)
            document = bench.source_store(matter).get_by_action_token(token)
            browser = source_browser_projection(matter, document.document_id, browse,
                _source_review_return_href(slug, request.query_params.get("entity_return_to", ""))) if browse else None
            bench.workspace.update_source_review_state(
                matter.matter_id,
                (document.document_id,),
                "reviewed",
                context.principal_id,
            )
            remaining = bench.workspace.source_catalog_page(
                matter.matter_id,
                tone="ready",
                review_state="unreviewed",
                sort="oldest",
                limit=1,
            )
        except KeyError as exc:
            raise HTTPException(404, "Source not found") from exc
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_url(f"/matters/{slug}/sources/{token}", error=str(exc), browse=browse, entity_return_to=origin),
                status_code=303,
            )
        audit(
            request,
            "source.review_continue",
            "success",
            context=context,
            matter=matter,
            object_type="source",
            object_id=document.document_id,
            details={"count": 1, "state": "reviewed"},
        )
        if browser is not None:
            return RedirectResponse(
                browser["next"]["href"] if browser["next"] else (origin or browser["library_href"]),
                status_code=303,
            )
        if remaining.items:
            following = remaining.items[0]
            return RedirectResponse(
                _query_url(
                    source_catalog_href(matter, following),
                    notice="Source reviewed · next item opened", entity_return_to=origin,
                ),
                status_code=303,
            )
        if origin:
            return RedirectResponse(origin, status_code=303)
        return RedirectResponse(
            _query_url(
                f"/matters/{matter.slug}/home",
                notice="Review queue complete",
            ),
            status_code=303,
        )

    @app.post(
        "/matters/{slug}/sources/{token}/ask",
        dependencies=[Depends(require_csrf)],
    )
    def ask_using_source(request: Request, slug: str, token: str):
        context = auth_context(request)
        wants_json = "application/json" in request.headers.get("accept", "")
        try:
            matter = authorized_matter(request, slug)
            with bench.source_store(matter).mutation_guard(), bench.workspace._lock:
                refresh_context_authority(request, slug, context, False)
                document = bench.source_store(matter).get_by_action_token(token)
                if document.state != "ready":
                    raise WorkspaceProblem(
                        "This source must finish processing before it can answer questions."
                    )
                label = f"Only · {document.display_name}"
                source_set = bench.workspace.singleton_source_set(
                    matter.matter_id,
                    document.document_id,
                    label[:160],
                    context.principal_id,
                )
        except KeyError as exc:
            raise HTTPException(404, "Source not found") from exc
        except WorkspaceProblem as exc:
            if wants_json:
                return JSONResponse({"message": str(exc)}, status_code=409, headers={"Cache-Control": "no-store"})
            return RedirectResponse(
                _query_url(f"/matters/{slug}/sources/{token}", error=str(exc)),
                status_code=303,
            )
        audit(
            request,
            "source.ask_scope",
            "success",
            context=context,
            matter=matter,
            object_type="source_set",
            object_id=source_set.source_set_id,
            details={"count": 1},
        )
        if wants_json:
            return JSONResponse({"source_set_id": source_set.source_set_id, "name": label[:160]},
                                headers={"Cache-Control": "no-store"})
        return RedirectResponse(
            _query_url(
                f"/matters/{slug}",
                source_set=source_set.source_set_id,
                notice="Answer scope limited to this source",
                entity_return_to=_source_review_return_href(slug, request.query_params.get("entity_return_to", "")),
            )
            + "#matter-question",
            status_code=303,
        )

    @app.get(
        "/matters/{slug}/sources/{token}/content",
        dependencies=[Depends(require_matter_response_lease)],
    )
    @app.head(
        "/matters/{slug}/sources/{token}/content",
        dependencies=[Depends(require_matter_response_lease)],
    )
    def source_content(
        request: Request,
        slug: str,
        token: str,
        range_header: str = Header("", alias="Range"),
    ):
        try:
            matter = response_lease_matter(request, slug)
            store = bench.source_store(matter)
            document = store.get_by_action_token(token)
        except KeyError as exc:
            raise HTTPException(404, "Source not found") from exc
        if document.origin != "upload" or not document.stored_name:
            raise HTTPException(404, "The original is not stored in this workbench.")
        if document.media_type in ARCHIVE_MEDIA_TYPES.values():
            raise HTTPException(404, "Inspect archive members separately.")
        if document.media_type in MOBILE_MEDIA_TYPES.values():
            raise HTTPException(404, "Review the extracted events. Active originals have no inline preview.")
        if is_stored_load_file(document.origin, document.media_type, document.display_name):
            raise HTTPException(404, "Load files have no preview or direct download.")
        response_media_type = document.media_type
        expected_size = document.size
        compatible_copy = False
        if is_media_type(document.media_type):
            try:
                path, response_media_type, expected_size, compatible_copy = (
                    store.browser_playback_source(document.document_id)
                )
            except UploadProblem as exc:
                raise HTTPException(409, "This source is unavailable for review.") from exc
            allowed_parent = store.derived if compatible_copy else store.files
        else:
            path = store.files / document.stored_name
            allowed_parent = store.files
        if path.parent != allowed_parent:
            raise HTTPException(404, "Source not found")
        parsed_range: tuple[int | None, int | None] | None = None
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
            if (
                match is None
                or (not match.group(1) and not match.group(2))
                or len(match.group(1)) > 20
                or len(match.group(2)) > 20
            ):
                return Response(
                    status_code=416,
                    headers={"Content-Range": f"bytes */{expected_size}"},
                )
            parsed_range = (
                int(match.group(1)) if match.group(1) else None,
                int(match.group(2)) if match.group(2) else None,
            )
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != expected_size:
                raise OSError
        except OSError as exc:
            try:
                os.close(descriptor)
            except (NameError, OSError):
                pass
            raise HTTPException(409, "This source is unavailable for review.") from exc
        size = int(metadata.st_size)
        start, end = 0, max(size - 1, 0)
        status_code = 200
        if parsed_range is not None:
            first, last = parsed_range
            if first is not None:
                start = first
                end = last if last is not None else end
            else:
                suffix_length = last or 0
                start = max(size - suffix_length, 0)
            end = min(end, size - 1)
            if start < 0 or start > end or start >= size:
                os.close(descriptor)
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
            status_code = 206
        length = end - start + 1

        def stream() -> Iterator[bytes]:
            remaining = length
            try:
                os.lseek(descriptor, start, os.SEEK_SET)
                while remaining:
                    chunk = os.read(descriptor, min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
            finally:
                os.close(descriptor)

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
            "Content-Disposition": "inline",
            "Cache-Control": "no-store",
            "X-Frame-Options": "SAMEORIGIN",
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'self'",
            **response_headers("Playback", "compatible-copy" if compatible_copy else "original"),
        }
        if status_code == 206:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        if request.method == "HEAD":
            os.close(descriptor)
            return transfer_matter_response_lease(
                request,
                Response(
                    status_code=status_code,
                    media_type=response_media_type,
                    headers=headers,
                ),
            )
        return transfer_matter_response_lease(
            request,
            StreamingResponse(
                stream(),
                status_code=status_code,
                media_type=response_media_type,
                headers=headers,
            ),
        )

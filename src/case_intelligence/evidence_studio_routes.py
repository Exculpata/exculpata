"""Authorized HTML partial, visual rendering, compare, triage, and SSE routes."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
import json
import math
import time
from urllib.parse import urlencode

from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse

from .answer_presentation import answer_failure_notice
from .discovery_triage import build_discovery_triage_briefing
from .media_evidence import format_timestamp
from .media_segments import transcript_speaker_labels
from .pilot_uploads import UploadProblem, is_media_type
from .review_navigation import matter_return_path
from .source_find import MAX_FIND_CHARS, highlight_find
from .visual_evidence import VisualEvidenceUnavailable, render_document_page, supports_visual_render
from .workbench_assistant import WorkbenchToolBackend
from .workspace_store import WorkspaceProblem

_ANSWER_STAGE_LABELS = {
    "queued": "Waiting in the answer queue",
    "retrieving": "Finding relevant support",
    "reranking": "Prioritizing support",
    "generating": "Drafting from the best support",
    "verifying": "Checking citations and text",
    "complete": "Answer ready",
    "failed": "Answer needs attention",
    "cancelling": "Cancelling this request",
    "cancelled": "Answer cancelled",
}
_TERMINAL_JOB_STATES = frozenset({"succeeded", "failed", "cancelled"})


def _query_href(path: str, **params: object) -> str:
    items = [(k, str(v)) for k, v in params.items() if v not in (None, "")]
    return f"{path}?{urlencode(items)}" if items else path


def _csrf_value(context) -> str:
    return getattr(context, "csrf_token", "") or (
        context.session.csrf_token if getattr(context, "session", None) else ""
    )


def _reference_for_unit(bench, matter, store, document, target_unit: int) -> dict[str, object] | None:
    if getattr(document, "state", "") != "ready":
        return None
    units = document.parsed_units()
    if not units:
        return None
    media_type = str(getattr(document, "media_type", "") or "").strip().casefold()
    is_paged = media_type in {"application/pdf", "image/tiff"}
    matched_idx: int | None = None
    for pos, candidate_unit in enumerate(units, 1):
        unit_key = int(getattr(candidate_unit, "number", pos) or pos) if is_paged else pos
        if unit_key == target_unit:
            matched_idx = pos - 1
            break
    if matched_idx is None:
        if is_paged:
            return None
        matched_idx = min(max(int(target_unit), 1), len(units)) - 1
    idx = matched_idx
    unit = units[idx]
    if not str(getattr(unit, "text", "") or "").strip():
        return None
    cand = bench._candidate(matter, document, unit, idx + 1)
    wc = bench._citation(matter, cand, store=store)
    return {
        "document_id": wc.document_id,
        "source_version_id": wc.source_version_id,
        "source_name": wc.source_name,
        "location": wc.location,
        "unit_number": int(getattr(unit, "number", idx + 1)),
        "chunk_id": wc.chunk_id,
        "excerpt_digest": wc.excerpt_digest,
        "excerpt": str(wc.excerpt or unit.text)[:5900],
        "support_token": wc.support_token,
    }


def _reference_for_citation(bench, matter, store, document, citation: Mapping[str, object]) -> dict[str, object] | None:
    if getattr(document, "state", "") != "ready":
        return None
    expected_version = str(citation.get("source_version_id") or "").strip()
    doc_version = str(getattr(document, "version_id", "") or "").strip()
    if expected_version and expected_version != doc_version:
        return None
    target_location = str(citation.get("location") or "").strip()
    expected_digest = str(citation.get("excerpt_digest") or "").strip()
    support_token = str(citation.get("support_token") or "").strip()

    def _format_ref(doc, unit, ordinal: int) -> dict[str, object]:
        cand = bench._candidate(matter, doc, unit, ordinal)
        wc = bench._citation(matter, cand, store=store)
        return {
            "document_id": wc.document_id,
            "source_version_id": wc.source_version_id,
            "source_name": wc.source_name,
            "location": wc.location,
            "unit_number": int(getattr(unit, "number", ordinal)),
            "chunk_id": wc.chunk_id,
            "excerpt_digest": wc.excerpt_digest,
            "excerpt": str(wc.excerpt or unit.text)[:5900],
            "support_token": wc.support_token,
        }

    if support_token:
        try:
            found_doc, found_units, found_idx = bench._find_support(matter, support_token, store=store)
        except KeyError:
            found_doc = None
        if found_doc is not None and found_doc.document_id == document.document_id and getattr(found_doc, "state", "") == "ready":
            if not expected_version or str(getattr(found_doc, "version_id", "") or "").strip() == expected_version:
                unit = found_units[found_idx]
                if str(getattr(unit, "text", "") or "").strip():
                    ref = _format_ref(found_doc, unit, found_idx + 1)
                    if (not target_location or ref["location"] == target_location) and (
                        not expected_digest or ref["excerpt_digest"] == expected_digest
                    ):
                        return ref

    if not target_location:
        return None

    for ordinal, unit in enumerate(document.parsed_units(), 1):
        if not str(getattr(unit, "text", "") or "").strip():
            continue
        ref = _format_ref(document, unit, ordinal)
        if ref["location"] == target_location and (not expected_digest or ref["excerpt_digest"] == expected_digest):
            return ref
    return None


def _build_compare_pane(bench, matter, store, token: str, unit_number: int, query_text: str) -> dict[str, object]:
    if not token:
        return {"selected": False}
    try:
        doc = store.get_by_action_token(token)
    except KeyError:
        return {"selected": False, "missing": True}
    units = doc.parsed_units() if doc.state == "ready" else ()
    media_type = str(doc.media_type or "").strip().casefold()
    is_paged = media_type in {"application/pdf", "image/tiff"}
    total_units = max(int(getattr(doc, "page_count", 0) or 0), len(units), 1) if is_paged else max(len(units), 1)
    clamped = min(max(int(unit_number or 1), 1), total_units)
    matched = None
    for idx, candidate in enumerate(units, 1):
        unit_key = int(getattr(candidate, "number", idx) or idx) if is_paged else idx
        if unit_key == clamped:
            matched = candidate
            break
    if not is_paged and matched is None and 1 <= clamped <= len(units):
        matched = units[clamped - 1]
    clean_q = " ".join(str(query_text or "").split())[:MAX_FIND_CHARS]
    text = str(getattr(matched, "text", "") or "")
    visual_url = (
        f"/matters/{matter.slug}/sources/{token}/page-image?page={clamped}&max_edge=1600"
        if supports_visual_render(media_type)
        else ""
    )
    is_media = is_media_type(media_type)
    playback_url = f"/matters/{matter.slug}/sources/{token}/content" if is_media else ""
    playback_type = (
        doc.playback_media_type
        if getattr(doc, "playback_state", "") in {"original", "ready"} and getattr(doc, "playback_media_type", "")
        else media_type
    )
    return {
        "selected": True,
        "action_token": token,
        "document_id": doc.document_id,
        "source_version_id": str(getattr(doc, "version_id", "") or ""),
        "source_basis": bench.source_note_basis(doc),
        "display_name": doc.display_name,
        "media_type": media_type,
        "state": doc.state,
        "unit": clamped,
        "total_units": total_units,
        "unit_label": f"Page {clamped} of {total_units}" if is_paged else f"Section {clamped} of {total_units}",
        "visual_url": visual_url,
        "is_media": is_media,
        "player_kind": "video" if getattr(doc, "has_video", False) else "audio",
        "playback_url": playback_url,
        "playback_type": playback_type,
        "text": text,
        "highlighted_text": highlight_find(text, clean_q) if (clean_q and text) else None,
        "find_query": clean_q,
        "review_href": f"/matters/{matter.slug}/sources/{token}?unit={clamped}",
        "can_re_ocr": media_type == "application/pdf" and getattr(doc, "origin", "") == "upload",
    }


def _sse_job_payload(bench, matter, principal_id: str, job) -> tuple[dict[str, object], int]:
    stage_label = _ANSWER_STAGE_LABELS.get(job.stage, job.stage)
    if job.state == "running" and job.stage == "queued":
        stage_label = "Starting your answer"
    conv = bench.workspace.get_conversation(matter.matter_id, job.conversation_id)
    events = bench.workspace.answer_events(matter.matter_id, principal_id, job.job_id)
    queue_pos = bench.workspace.answer_queue_position(matter.matter_id, principal_id, job.job_id)
    payload: dict[str, object] = {
        "job_id": job.job_id,
        "conversation_id": job.conversation_id,
        "conversation_title": conv.title,
        "state": job.state,
        "stage": job.stage,
        "stage_label": stage_label,
        "message": answer_failure_notice(job.message),
        "queue_position": queue_pos,
        "attempts": job.attempts,
        "started_at": job.started_at,
        "can_cancel": job.state in {"queued", "running"},
        "can_retry": job.state in {"failed", "cancelled"},
        "status_url": f"/matters/{matter.slug}/answer-jobs/{job.job_id}",
        "result_url": f"/matters/{matter.slug}/answer-jobs/{job.job_id}/result",
        "cancel_url": f"/matters/{matter.slug}/answer-jobs/{job.job_id}/cancel",
        "retry_url": f"/matters/{matter.slug}/answer-jobs/{job.job_id}/retry",
        "workspace_url": f"/matters/{matter.slug}?conversation={job.conversation_id}#latest",
        "fragment_url": f"/matters/{matter.slug}/assistant?conversation={job.conversation_id}",
    }
    return payload, len(events)


def install_evidence_studio_routes(
    app,
    *,
    bench,
    authorized_matter,
    auth_context,
    templates,
    audit,
) -> None:
    """Register Evidence Studio partials, visual page rendering, compare, triage, re-OCR, and SSE."""
    app_ctx = getattr(app.state, "app_context", None)
    require_csrf = getattr(app_ctx, "require_csrf", None)
    base_context = getattr(app_ctx, "base_context", None)
    csrf_deps = [Depends(require_csrf)] if require_csrf is not None else []

    def _base(request: Request, matter) -> dict[str, object]:
        if callable(base_context):
            return dict(base_context(request, matter))
        ctx = auth_context(request)
        return {"csrf_token": _csrf_value(ctx)}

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
        visual_page_href = ""
        compare_href = ""
        source_token = ""
        unit_number = 1
        if hasattr(bench, "_find_support") and hasattr(bench, "source_store"):
            try:
                store = bench.source_store(matter)
                document, units, index = bench._find_support(matter, support_token, store=store)
                source_token = store.action_token(document)
                unit_number = max(1, int(getattr(units[index], "number", index + 1) or 1))
                compare_href = _query_href(
                    f"/matters/{matter.slug}/compare",
                    left=source_token,
                    left_unit=unit_number,
                )
                if supports_visual_render(getattr(document, "media_type", "")):
                    visual_page_href = (
                        f"/matters/{matter.slug}/sources/{source_token}/page-image"
                        f"?page={unit_number}&max_edge=1400"
                    )
            except KeyError:
                pass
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
                "csrf_token": _csrf_value(context),
                "entity_return_to": entity_return_to,
                "support_close_href": close_href,
                "support_return_to": support_return_to,
                "visual_page_href": visual_page_href,
                "compare_href": compare_href,
                "source_token": source_token,
                "unit_number": unit_number,
            },
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/matters/{slug}/sources/{token}/page-image")
    def source_page_image(
        request: Request,
        slug: str,
        token: str,
        page: int = Query(1, ge=1, le=5000),
        max_edge: int = Query(1800, ge=400, le=2400),
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        store = bench.source_store(matter)
        try:
            document = store.get_by_action_token(token)
        except KeyError as exc:
            raise HTTPException(404, "Source not found") from exc
        try:
            rendered = render_document_page(
                bench, matter, store, document, page=page, max_edge=max_edge
            )
        except VisualEvidenceUnavailable as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        audit(
            request,
            "evidence_studio_page_render",
            "success",
            context=context,
            matter=matter,
            object_type="source",
            object_id=document.document_id,
            details={"unit_count": rendered.page_number},
        )
        return Response(
            content=rendered.content,
            media_type=rendered.media_type,
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": "inline",
                "X-Page-Number": str(rendered.page_number),
                "X-Page-Count": str(rendered.page_count),
            },
        )

    @app.get("/matters/{slug}/support/{support_token}/page-image")
    def support_page_image(
        request: Request,
        slug: str,
        support_token: str,
        max_edge: int = Query(1600, ge=400, le=2400),
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        store = bench.source_store(matter)
        try:
            document, units, index = bench._find_support(matter, support_token, store=store)
        except KeyError as exc:
            raise HTTPException(404, "Supporting source is unavailable") from exc
        unit_number = max(1, int(getattr(units[index], "number", index + 1) or 1))
        try:
            rendered = render_document_page(
                bench, matter, store, document, page=unit_number, max_edge=max_edge
            )
        except VisualEvidenceUnavailable as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        audit(
            request,
            "evidence_studio_page_render",
            "success",
            context=context,
            matter=matter,
            object_type="source",
            object_id=document.document_id,
            details={"unit_count": rendered.page_number},
        )
        return Response(
            content=rendered.content,
            media_type=rendered.media_type,
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": "inline",
                "X-Page-Number": str(rendered.page_number),
                "X-Page-Count": str(rendered.page_count),
            },
        )

    @app.get("/matters/{slug}/compare", response_class=HTMLResponse)
    def compare_sources_page(
        request: Request,
        slug: str,
        left: str = "",
        left_unit: int = Query(1, ge=1, le=5000),
        right: str = "",
        right_unit: int = Query(1, ge=1, le=5000),
        left_q: str = "",
        right_q: str = "",
        notice: str = "",
        error: str = "",
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        store = bench.source_store(matter)
        docs = sorted(store.documents.values(), key=lambda d: (d.display_name.casefold(), d.document_id))
        source_options = [
            {
                "token": store.action_token(d),
                "display_name": d.display_name,
                "media_type": d.media_type,
                "state": d.state,
            }
            for d in docs
        ]
        if not left and source_options:
            left = str(source_options[0]["token"])
        if not right and len(source_options) >= 2:
            right = str(source_options[1]["token"])
        elif not right and source_options:
            right = str(source_options[0]["token"])

        left_pane = _build_compare_pane(bench, matter, store, left, left_unit, left_q)
        right_pane = _build_compare_pane(bench, matter, store, right, right_unit, right_q)
        audit(request, "evidence_studio_compare_open", "success", context=context, matter=matter)
        response = templates.TemplateResponse(
            request,
            "workbench_compare.html",
            {
                **_base(request, matter),
                "request": request,
                "matter": matter,
                "source_options": source_options,
                "left_pane": left_pane,
                "right_pane": right_pane,
                "left_token": left,
                "right_token": right,
                "left_q": left_q,
                "right_q": right_q,
                "notice": notice,
                "error": error,
            },
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/matters/{slug}/compare/note", dependencies=csrf_deps)
    def save_compare_note(
        request: Request,
        slug: str,
        left_token: str = Form("", max_length=64),
        left_unit: int = Form(1, ge=1, le=5000),
        left_version_id: str = Form("", max_length=128),
        left_source_basis: str = Form("", max_length=64),
        right_token: str = Form("", max_length=64),
        right_unit: int = Form(1, ge=1, le=5000),
        right_version_id: str = Form("", max_length=128),
        right_source_basis: str = Form("", max_length=64),
        title: str = Form(..., max_length=160),
        body: str = Form(..., max_length=20_000),
        left_q: str = Form("", max_length=240),
        right_q: str = Form("", max_length=240),
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        store = bench.source_store(matter)
        refs: list[dict[str, object]] = []
        seen_tokens: set[str] = set()
        try:
            with store.mutation_guard(), bench.workspace._lock:
                bench.workspace.membership(matter.matter_id, context.principal_id)
                for tok, u_num, exp_ver, exp_basis in (
                    (left_token, left_unit, left_version_id, left_source_basis),
                    (right_token, right_unit, right_version_id, right_source_basis),
                ):
                    if not tok:
                        continue
                    clean_ver = exp_ver.strip()
                    clean_basis = exp_basis.strip()
                    if not clean_ver or not clean_basis:
                        raise WorkspaceProblem("Reload the comparison before saving your note.")
                    try:
                        doc = store.get_by_action_token(tok)
                    except KeyError as exc:
                        raise WorkspaceProblem(
                            "A compared source is no longer available. Reload the comparison before saving your note."
                        ) from exc
                    if doc.state != "ready" or doc.version_id != clean_ver:
                        raise WorkspaceProblem(
                            "A compared source changed or is unavailable. Reload the comparison before saving your note."
                        )
                    if clean_basis != bench.source_note_basis(doc):
                        raise WorkspaceProblem(
                            "A compared source text changed while you were writing. Reload and check both sources before saving your note."
                        )
                    ref = _reference_for_unit(bench, matter, store, doc, u_num)
                    if ref is not None and str(ref["support_token"]) not in seen_tokens:
                        seen_tokens.add(str(ref["support_token"]))
                        refs.append(ref)
                item, _created = bench.workspace.create_notebook_item(
                    matter.matter_id,
                    context.principal_id,
                    item_type="note",
                    status="needs_review",
                    title=title,
                    body=body,
                    origin="manual",
                    references=refs,
                )
        except WorkspaceProblem as exc:
            dest = _query_href(
                f"/matters/{matter.slug}/compare",
                left=left_token,
                left_unit=left_unit,
                right=right_token,
                right_unit=right_unit,
                left_q=left_q,
                right_q=right_q,
                error=str(exc),
            )
            return RedirectResponse(dest, status_code=303)
        audit(
            request,
            "compare.note_create",
            "success",
            context=context,
            matter=matter,
            object_type="notebook_item",
            object_id=item.item_id,
            details={"source_count": len(refs)},
        )
        dest = _query_href(
            f"/matters/{matter.slug}/compare",
            left=left_token,
            left_unit=left_unit,
            right=right_token,
            right_unit=right_unit,
            left_q=left_q,
            right_q=right_q,
            notice="Comparison note saved to case notes.",
        )
        return RedirectResponse(dest, status_code=303)

    @app.get("/matters/{slug}/sources/{token}/transcript-segments", response_class=HTMLResponse)
    def source_transcript_segments_partial(
        request: Request,
        slug: str,
        token: str,
        page: int = Query(1, ge=1, le=5000),
        q: str = "",
        speaker: str = "",
        flag: str = "",
        browse: str = "",
        entity_return_to: str = "",
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        try:
            media = bench.media_review(matter, token)
        except KeyError as exc:
            raise HTTPException(404, "Media recording not found") from exc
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
        total_pages = max(math.ceil(len(selected) / page_size), 1)
        clamped_page = min(page, total_pages)
        offset = (clamped_page - 1) * page_size
        page_segments = selected[offset : offset + page_size]
        response = templates.TemplateResponse(
            request,
            "workbench_transcript_segments_partial.html",
            {
                "request": request,
                "matter": matter,
                "media": media,
                "csrf_token": _csrf_value(context),
                "segments": page_segments,
                "segment_total": len(selected),
                "segment_first": offset + 1 if selected else 0,
                "segment_last": offset + len(page_segments),
                "segment_page": clamped_page,
                "segment_pages": total_pages,
                "transcript_query": q,
                "transcript_speaker": speaker,
                "transcript_flag": flag,
                "speaker_labels": speaker_labels,
                "browse": browse,
                "entity_return_to": matter_return_path(matter.slug, entity_return_to),
                "format_timestamp": format_timestamp,
            },
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/matters/{slug}/sources/{token}/re-ocr", dependencies=csrf_deps)
    def re_ocr_source(
        request: Request,
        slug: str,
        token: str,
        return_to: str = Form("", max_length=2048),
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        store = bench.source_store(matter)
        try:
            document = store.get_by_action_token(token)
        except KeyError as exc:
            raise HTTPException(404, "Source not found") from exc
        safe_return = matter_return_path(matter.slug, return_to) or f"/matters/{matter.slug}/sources/{token}"
        try:
            updated = store.reprocess_pdf_with_ocr(document.document_id)
            bench.index_document(matter, updated.document_id)
        except (UploadProblem, KeyError) as exc:
            return RedirectResponse(
                _query_href(safe_return, error=str(exc)),
                status_code=303,
            )
        audit(
            request,
            "source.re_ocr",
            "success",
            context=context,
            matter=matter,
            object_type="source",
            object_id=updated.document_id,
            details={"state": updated.state},
        )
        return RedirectResponse(
            _query_href(safe_return, notice=f"OCR reprocessing completed ({updated.state})."),
            status_code=303,
        )

    @app.get("/matters/{slug}/triage", response_class=HTMLResponse)
    def discovery_triage_page(
        request: Request,
        slug: str,
        notice: str = "",
        error: str = "",
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        store = bench.source_store(matter)
        backend = WorkbenchToolBackend(bench, actor_id=context.principal_id)
        briefing = build_discovery_triage_briefing(backend, matter.matter_id, limit=50)
        tokens_by_doc = {doc.document_id: store.action_token(doc) for doc in store.documents.values()}

        ocr_candidates: list[dict[str, object]] = []
        for doc in sorted(store.documents.values(), key=lambda d: (d.display_name.casefold(), d.document_id)):
            if str(doc.media_type or "").casefold() != "application/pdf":
                continue
            text_chars = 0
            if doc.state == "ready":
                try:
                    text_chars = sum(len(u.text.strip()) for u in doc.iter_parsed_units())
                except (OSError, RuntimeError, TypeError, ValueError):
                    text_chars = 0
            if doc.state != "ready" or text_chars < 40:
                tok = tokens_by_doc[doc.document_id]
                ocr_candidates.append({
                    "action_token": tok,
                    "document_id": doc.document_id,
                    "display_name": doc.display_name,
                    "state": doc.state,
                    "text_chars": text_chars,
                    "message": doc.message or "Low or missing extracted text; run OCR to extract scanned pages.",
                    "can_re_ocr": doc.origin == "upload",
                    "source_href": f"/matters/{matter.slug}/sources/{tok}",
                })

        saved_keys = {
            str(getattr(item, "title", "")).casefold()
            for item in bench.workspace.all_notebook_items(matter.matter_id, context.principal_id)
            if getattr(item, "status", "") != "dismissed"
        }
        enriched_proposals: list[dict[str, object]] = []
        for prop in briefing.proposals:
            cite_views = []
            distinct_tokens: list[str] = []
            for cite in prop.citations:
                doc_id = str(cite.get("document_id") or "")
                tok = tokens_by_doc.get(doc_id, "")
                if tok and tok not in distinct_tokens:
                    distinct_tokens.append(tok)
                cite_views.append({
                    "source_name": str(cite.get("source_name") or doc_id),
                    "location": str(cite.get("location") or ""),
                    "href": f"/matters/{matter.slug}/sources/{tok}" if tok else "",
                })
            compare_href = ""
            if len(distinct_tokens) >= 2:
                compare_href = _query_href(
                    f"/matters/{matter.slug}/compare",
                    left=distinct_tokens[0],
                    right=distinct_tokens[1],
                )
            elif len(distinct_tokens) == 1:
                compare_href = _query_href(
                    f"/matters/{matter.slug}/compare",
                    left=distinct_tokens[0],
                )
            enriched_proposals.append({
                "proposal_id": prop.proposal_id,
                "category": prop.category,
                "label": prop.label,
                "title": prop.title,
                "detail": prop.detail,
                "disclosure_note": prop.disclosure_note,
                "citations": cite_views,
                "compare_href": compare_href,
                "already_saved": prop.title.casefold() in saved_keys,
            })

        audit(request, "evidence_studio_triage_open", "success", context=context, matter=matter)
        response = templates.TemplateResponse(
            request,
            "workbench_triage.html",
            {
                **_base(request, matter),
                "request": request,
                "matter": matter,
                "briefing": briefing,
                "proposals": enriched_proposals,
                "ocr_candidates": ocr_candidates,
                "notice": notice,
                "error": error,
            },
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/matters/{slug}/triage/save", dependencies=csrf_deps)
    def save_triage_proposal(
        request: Request,
        slug: str,
        proposal_id: str = Form(..., max_length=64),
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        backend = WorkbenchToolBackend(bench, actor_id=context.principal_id)
        briefing = build_discovery_triage_briefing(backend, matter.matter_id, limit=50)
        matched = next((p for p in briefing.proposals if p.proposal_id == proposal_id), None)
        if matched is None:
            raise HTTPException(404, "Triage item was not found in this matter's current scan.")
        store = bench.source_store(matter)
        refs: list[dict[str, object]] = []
        seen_tokens: set[str] = set()
        for cite in matched.citations:
            doc_id = str(cite.get("document_id") or "")
            if not doc_id:
                continue
            try:
                doc = store.get(doc_id)
            except KeyError:
                continue
            ref = _reference_for_citation(bench, matter, store, doc, cite)
            if ref is not None and str(ref["support_token"]) not in seen_tokens:
                seen_tokens.add(str(ref["support_token"]))
                refs.append(ref)
        item_type = "issue" if matched.category in {"discovery_demand", "disclosure_review"} else "note"
        try:
            item, created = bench.workspace.create_notebook_item(
                matter.matter_id,
                context.principal_id,
                item_type=item_type,
                status="needs_review",
                title=matched.title[:160],
                body=matched.detail,
                origin="manual",
                dedupe_key=f"triage:{matched.proposal_id}",
                references=refs,
            )
        except WorkspaceProblem as exc:
            return RedirectResponse(
                _query_href(f"/matters/{matter.slug}/triage", error=str(exc)),
                status_code=303,
            )
        audit(
            request,
            "triage.proposal_save",
            "success",
            context=context,
            matter=matter,
            object_type="notebook_item",
            object_id=item.item_id,
            details={"created": created},
        )
        return RedirectResponse(
            _query_href(
                f"/matters/{matter.slug}/triage",
                notice="Saved triage item to case notes." if created else "Triage item is already saved in case notes.",
            ),
            status_code=303,
        )

    @app.get("/matters/{slug}/answer-jobs/{job_id}/events")
    async def answer_job_events(request: Request, slug: str, job_id: str):
        context = auth_context(request)
        try:
            matter = authorized_matter(request, slug)
            initial_job = bench.workspace.get_answer_job(
                matter.matter_id, context.principal_id, job_id
            )
        except KeyError as exc:
            raise HTTPException(404, "Answer request not found") from exc

        async def event_stream():
            last_signature = None
            last_ping = time.monotonic()
            deadline = last_ping + 180.0
            live_matter = matter
            current = initial_job
            first_iteration = True
            while True:
                if await request.is_disconnected():
                    break
                if not first_iteration:
                    try:
                        live_context = auth_context(request)
                        if live_context.principal_id != context.principal_id:
                            break
                        live_matter = authorized_matter(request, slug)
                        if live_matter.matter_id != matter.matter_id:
                            break
                        current = bench.workspace.get_answer_job(
                            live_matter.matter_id, live_context.principal_id, job_id
                        )
                    except (HTTPException, KeyError, WorkspaceProblem):
                        break
                first_iteration = False
                payload, event_count = _sse_job_payload(
                    bench, live_matter, context.principal_id, current
                )
                sig = (
                    payload["state"],
                    payload["stage"],
                    payload["message"],
                    payload["queue_position"],
                    event_count,
                )
                if sig != last_signature:
                    last_signature = sig
                    yield f"event: status\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"
                if str(payload["state"]) in _TERMINAL_JOB_STATES:
                    break
                now = time.monotonic()
                if now >= deadline:
                    break
                if now - last_ping >= 15.0:
                    last_ping = now
                    yield ": keepalive\n\n"
                await asyncio.sleep(0.35)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )

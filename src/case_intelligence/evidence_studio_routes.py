"""Authorized HTML partial, visual rendering, compare, triage, and SSE routes."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
import hashlib
import json
import math
import re
import time
from urllib.parse import urlencode

from fastapi import Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse

from .answer_presentation import answer_failure_notice
from .case_assistant_tools import SourceRef
from .evidence_clocks import compare_clocks
from .discovery_triage import build_discovery_triage_briefing
from .evidence_contracts import format_timestamp
from .media_segments import transcript_speaker_labels
from .upload_contracts import UploadProblem, is_media_type
from .review_navigation import matter_return_path
from .source_find import MAX_FIND_CHARS, find_pattern, highlight_find
from .visual_evidence import (
    VisualEvidenceUnavailable, highlighted_png, render_document_page, supports_visual_render,
)
from .workbench_assistant import WorkbenchToolBackend, _verify_original_integrity
from .workbench_assistant_search import _build_attachment_citation, secondary_note_candidate
from .store_records import WorkspaceProblem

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

    if not support_token or not target_location or not expected_digest:
        return None
    try:
        ref = bench.notebook_reference_from_support(matter, support_token, store=store)
    except KeyError:
        return None
    if (ref["document_id"] != document.document_id or ref["source_version_id"] != doc_version
            or ref["location"] != target_location or ref["excerpt_digest"] != expected_digest):
        return None
    return ref


def _focus_excerpt(text: str, focus: str) -> str:
    """Return only an unambiguous literal span of the canonical unit."""
    pattern = find_pattern(focus)
    if not pattern:
        return text
    # Keep signed quantities and larger words intact when saving a selected span.
    matches = re.finditer(r"(?<!\S)" + pattern.pattern + r"(?!\S)", text, pattern.flags)
    first = next(matches, None)
    return first.group() if first and next(matches, None) is None else ""


def _current_unit(unit) -> bool:
    return hashlib.sha256(unit.text.encode("utf-8")).hexdigest() == unit.excerpt_digest


def _current_support(bench, matter, store, doc, unit, token: str) -> bool:
    if _current_unit(unit):
        return True
    if not supports_visual_render(doc.media_type) or unit.excerpt_digest != doc.digest:
        return False
    # A visual inspection cites the original pixels, never a derived unit with a substituted digest.
    image = secondary_note_candidate(bench, matter, store, doc, token, unit.number)
    return bool(image and image.text == unit.text)


def _checked_card_reference(bench, matter, store, token: str, digest: str, focus: str):
    doc, units, index = bench._find_support(matter, token, store=store)
    unit = units[index]
    if not _current_support(bench, matter, store, doc, unit, token) or digest != unit.excerpt_digest:
        raise WorkspaceProblem("The displayed passage changed. Reopen both citations.")
    excerpt = _focus_excerpt(unit.text, focus)
    if not excerpt or len(excerpt) > 6_000:
        raise WorkspaceProblem("Choose one distinct, shorter passage in the comparison.")
    _verify_original_integrity(bench, store, doc.document_id)
    ref = bench.notebook_reference_from_support(matter, token, store=store)
    return {**ref, "excerpt": excerpt}


def _segment_view(segment):
    start = int(segment.start_ms if segment.start_ms is not None else segment.line_start or 0)
    end = int(segment.end_ms if segment.end_ms is not None else segment.line_end or 0)
    return {"start": start, "end": end, "label": format_timestamp(start, include_millis=True), "text": segment.text}


def _build_compare_pane(bench, matter, store, token: str, unit_number: int, query_text: str) -> dict[str, object]:
    if not token:
        return {"selected": False}
    try:
        doc = store.get_by_action_token(token)
    except KeyError:
        return {"selected": False, "missing": True}
    try:
        if doc.state == "ready":
            _verify_original_integrity(bench, store, doc.document_id)
        units = doc.parsed_units() if doc.state == "ready" else ()
    except (KeyError, OSError, RuntimeError, ValueError):
        return {"selected": False, "missing": True}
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
    visual = supports_visual_render(media_type)
    is_media = is_media_type(media_type)
    citation = None
    reference = None
    if matched and text.strip():
        if not _current_unit(matched):
            return {"selected": False, "missing": True}
        citation = bench._citation(matter, bench._candidate(matter, doc, matched, idx), store=store)
        reference = SourceRef(
            citation.document_id, citation.source_name, citation.location,
            citation.source_version_id, citation.excerpt_digest,
        )
    focus = clean_q if visual and clean_q and _focus_excerpt(text, clean_q) else ""
    visual_url = _query_href(
        f"/matters/{matter.slug}/sources/{token}/page-image",
        page=clamped, max_edge=1600, support=citation.support_token if citation else "",
        focus=clean_q if citation else "",
    ) if visual else ""
    segments = []
    if is_media and matched:
        segments = [_segment_view(unit) for unit in units[max(0, clamped - 3):clamped + 2]
                    if _current_unit(unit)]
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
        "citation": citation,
        "reference": reference,
        "focus": focus,
        "segments": segments,
        "start_ms": _segment_view(matched)["start"] if is_media and matched else 0,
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
    app_ctx = app.state.app_context
    base_context = app_ctx.base_context
    csrf_deps = [Depends(app_ctx.require_csrf)]
    lease_deps = [Depends(app_ctx.require_matter_response_lease)]

    def _base(request: Request, matter) -> dict[str, object]:
        if callable(base_context):
            return dict(base_context(request, matter))
        ctx = auth_context(request)
        return {"csrf_token": _csrf_value(ctx)}

    @app.get("/matters/{slug}/support/{support_token}", response_class=HTMLResponse, dependencies=lease_deps)
    def evidence_studio_support_partial(
        request: Request,
        slug: str,
        support_token: str,
        conversation: str = "",
        play: bool = False,
        entity_return_to: str = "",
        focus: str = Query("", max_length=MAX_FIND_CHARS),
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
        store = bench.source_store(matter)
        try:
            document, units, index = bench._find_support(matter, support_token, store=store)
            _verify_original_integrity(bench, store, document.document_id)
        except (KeyError, OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(409, "The cited original changed or is unavailable.") from exc
        unit = units[index]
        if (not _current_support(bench, matter, store, document, unit, support_token)
                or tuple(unit.text.splitlines() or [unit.text]) != support_view.lines):
            raise HTTPException(409, "The cited text changed. Reopen the source.")
        source_token = store.action_token(document)
        unit_number = unit.number if document.media_type in {"application/pdf", "image/tiff"} else index + 1
        compare_href = _query_href(
            f"/matters/{matter.slug}/compare", left=source_token, left_unit=unit_number, left_q=focus,
        )
        if supports_visual_render(document.media_type):
            visual_page_href = _query_href(
                f"/matters/{matter.slug}/sources/{source_token}/page-image",
                page=unit_number, max_edge=1600, support=support_token, focus=focus,
            )
        candidate = bench._candidate(matter, document, unit, index + 1)
        can_pin = support_token in bench._support_tokens(candidate)
        if not can_pin:
            secondary = secondary_note_candidate(bench, matter, store, document, support_token, unit.number)
            can_pin = bool(secondary and secondary.text == unit.text)
            if secondary and secondary.evidence_kind == "attachment":
                compare_href = _query_href(f"/matters/{matter.slug}/compare", left=source_token, left_support=support_token)
        authorized_matter(request, slug)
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
                "pin_digest": unit.excerpt_digest if can_pin else "",
                "focus": focus if _focus_excerpt(unit.text, focus) else "",
            },
        )
        response.headers["Cache-Control"] = "no-store"
        return app_ctx.transfer_matter_response_lease(request, response)

    def _page_response(request, slug, token, page, max_edge, support, focus, highlight):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        store = bench.source_store(matter)
        excerpt, digest = "", ""
        try:
            if support:
                document, units, index = bench._find_support(matter, support, store=store)
                unit = units[index]
                if token and (token != store.action_token(document) or page != unit.number):
                    raise KeyError(token)
                if not _current_support(bench, matter, store, document, unit, support):
                    raise HTTPException(409, "The cited text changed.")
                page, digest = unit.number, unit.excerpt_digest
                if digest != document.digest:
                    excerpt = _focus_excerpt(unit.text, focus)
            else:
                document = store.get_by_action_token(token)
            version = document.version_id
            rendered = render_document_page(
                bench, matter, store, document, page=page, max_edge=max_edge, excerpt=excerpt,
            )
            marked = highlighted_png(rendered) if highlight else None
            current = store.get(document.document_id)
            _verify_original_integrity(bench, store, current.document_id)
            if current.version_id != version or current.digest != rendered.source_digest:
                raise HTTPException(409, "The original changed during rendering.")
            if support:
                latest, current_units, ordinal = bench._find_support(matter, support, store=store)
                if latest.document_id != document.document_id or current_units[ordinal] != unit:
                    raise HTTPException(409, "The cited passage changed during rendering.")
        except KeyError as exc:
            raise HTTPException(404, "Supporting source is unavailable") from exc
        except VisualEvidenceUnavailable as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, "The original changed or is unavailable.") from exc
        authorized_matter(request, slug)
        audit(
            request, "evidence_studio_page_render", "success", context=context, matter=matter,
            object_type="source", object_id=document.document_id, details={"unit_count": rendered.page_number},
        )
        headers = {
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline", "X-Page-Number": str(rendered.page_number),
            "X-Page-Count": str(rendered.page_count), "X-Original-SHA256": rendered.source_digest,
            "X-Citation-Basis": rendered.bbox_basis, "X-Highlight-Applied": "1" if marked else "0",
        }
        if digest:
            headers["X-Excerpt-Digest"] = digest
        if rendered.bbox:
            headers["X-Citation-Bbox"] = ",".join(str(v) for v in rendered.bbox)
        response = Response(content=marked or rendered.content, media_type=rendered.media_type, headers=headers)
        return app_ctx.transfer_matter_response_lease(request, response)

    @app.get("/matters/{slug}/sources/{token}/page-image", dependencies=lease_deps)
    def source_page_image(
        request: Request, slug: str, token: str,
        page: int = Query(1, ge=1, le=5000), max_edge: int = Query(1800, ge=400, le=2400),
        support: str = Query("", max_length=64), focus: str = Query("", max_length=MAX_FIND_CHARS),
        highlight: bool = False,
    ):
        return _page_response(request, slug, token, page, max_edge, support, focus, highlight)

    @app.get("/matters/{slug}/support/{support_token}/page-image", dependencies=lease_deps)
    def support_page_image(
        request: Request, slug: str, support_token: str, max_edge: int = Query(1600, ge=400, le=2400),
        focus: str = Query("", max_length=MAX_FIND_CHARS), highlight: bool = False,
    ):
        return _page_response(request, slug, "", None, max_edge, support_token, focus, highlight)

    @app.get("/matters/{slug}/compare", response_class=HTMLResponse, dependencies=lease_deps)
    def compare_sources_page(
        request: Request,
        slug: str,
        left: str = "",
        left_support: str = Query("", max_length=40),
        right_support: str = Query("", max_length=40),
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

        def selected_pane(source, support, unit, query):
            # A selected attachment must survive navigation in the opposite pane.
            attached = source.startswith("att-")
            if attached:
                support = source.removeprefix("att-")
            if support:
                try:
                    doc, units, idx = bench._find_support(matter, support, store=store)
                    if not attached and store.action_token(doc) != source:
                        raise KeyError(support)
                    candidate = bench._candidate(matter, doc, units[idx], idx + 1)
                    if attached or support not in bench._support_tokens(candidate):
                        part = secondary_note_candidate(bench, matter, store, doc, support, units[idx].number)
                        if part is None or part.evidence_kind != "attachment" or part.text != units[idx].text:
                            raise KeyError(support)
                        cite = _build_attachment_citation(bench, matter, store, part)
                        option = f"att-{support}"
                        if not any(o["token"] == option for o in source_options):
                            source_options.append({"token": option, "display_name": cite.location})
                        return option, {
                            "selected": True, "attachment": True, "display_name": doc.display_name,
                            "citation": cite, "unit": 1, "total_units": 1, "unit_label": "Cited attachment",
                            "text": part.text, "highlighted_text": highlight_find(part.text, query) if query else None,
                            "reference": SourceRef(cite.document_id, cite.source_name, cite.location,
                                                   cite.source_version_id, cite.excerpt_digest),
                        }
                    unit = units[idx].number if supports_visual_render(doc.media_type) else idx + 1
                except KeyError as exc:
                    raise HTTPException(404, "The cited passage is no longer available.") from exc
            pane = _build_compare_pane(bench, matter, store, source, unit, query)
            if support:
                current = pane.get("citation")
                if (not current or current.chunk_id != candidate.chunk_id
                        or current.source_version_id != candidate.source_version_id
                        or current.excerpt_digest != candidate.excerpt_digest):
                    raise HTTPException(409, "The cited passage changed during comparison.")
            return source, pane

        left, left_pane = selected_pane(left, left_support, left_unit, left_q)
        right, right_pane = selected_pane(right, right_support, right_unit, right_q)
        clock = None
        if left_pane.get("reference") and right_pane.get("reference"):
            clock = compare_clocks(left_pane["text"], right_pane["text"], left_pane["reference"], right_pane["reference"])
        authorized_matter(request, slug)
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
                "clock": clock,
                "left_token": left,
                "right_token": right,
                "left_q": left_q,
                "right_q": right_q,
                "notice": notice,
                "error": error,
            },
        )
        response.headers["Cache-Control"] = "no-store"
        return app_ctx.transfer_matter_response_lease(request, response)

    @app.post("/matters/{slug}/compare/card", dependencies=csrf_deps, status_code=201)
    def save_impeachment_card(
        request: Request, slug: str,
        left_support: str = Form(..., max_length=40), left_digest: str = Form(..., max_length=64),
        right_support: str = Form(..., max_length=40), right_digest: str = Form(..., max_length=64),
        left_focus: str = Form("", max_length=MAX_FIND_CHARS),
        right_focus: str = Form("", max_length=MAX_FIND_CHARS),
        title: str = Form(..., max_length=160), body: str = Form("", max_length=20_000),
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        store = bench.source_store(matter)
        if left_support == right_support:
            raise HTTPException(409, "Pin two different citations.")
        try:
            with store.mutation_guard():
                refs = [
                    _checked_card_reference(bench, matter, store, token, digest, focus)
                    for token, digest, focus in (
                        (left_support, left_digest, left_focus), (right_support, right_digest, right_focus),
                    )
                ]
                if refs[0]["document_id"] == refs[1]["document_id"] and refs[0]["chunk_id"] == refs[1]["chunk_id"]:
                    raise WorkspaceProblem("Pin two different passages.")
                with bench.workspace._lock:
                    item, _ = bench.workspace.create_notebook_item(
                        matter.matter_id, context.principal_id, item_type="note", status="needs_review",
                        title=title, body=body, pinned=True, origin="manual", references=refs,
                    )
        except KeyError as exc:
            raise HTTPException(404, "The cited source or matter is unavailable.") from exc
        except WorkspaceProblem as exc:
            raise HTTPException(409, str(exc)) from exc
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, "One original changed or is unavailable. Reopen the citations.") from exc
        audit(request, "compare.card_create", "success", context=context, matter=matter,
              object_type="notebook_item", object_id=item.item_id, details={"source_count": len(refs)})
        return {"item_id": item.item_id}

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
                    try:
                        _verify_original_integrity(bench, store, doc.document_id)
                    except (ValueError, OSError, KeyError, RuntimeError) as exc:
                        raise WorkspaceProblem("One original changed or is unavailable.") from exc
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
        offset: int = Query(0, ge=0),
        ocr_offset: int = Query(0, ge=0),
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        store = bench.source_store(matter)
        backend = WorkbenchToolBackend(bench, actor_id=context.principal_id)
        briefing = build_discovery_triage_briefing(backend, matter.matter_id, limit=50, offset=offset)
        tokens_by_doc = {}
        ocr_candidates: list[dict[str, object]] = []
        ocr_count = 0
        cited = {cite.get("document_id") for prop in briefing.proposals for cite in prop.citations}
        for doc in store.documents.values():
            if doc.document_id in cited:
                tokens_by_doc[doc.document_id] = store.action_token(doc)
            if str(doc.media_type or "").casefold() != "application/pdf":
                continue
            text_chars = 0
            if doc.state == "ready":
                try:
                    text_chars = sum(len(u.text.strip()) for u in doc.iter_parsed_units())
                except (OSError, RuntimeError, TypeError, ValueError):
                    text_chars = 0
            if doc.state != "ready" or text_chars < 40:
                ocr_count += 1
                if not ocr_offset < ocr_count <= ocr_offset + 50:
                    continue
                tok = store.action_token(doc)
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

        saved_keys = bench.workspace.notebook_revisions_by_dedupe_keys(
            matter.matter_id, context.principal_id,
            [f"triage:{prop.proposal_id}" for prop in briefing.proposals],
        )
        enriched_proposals: list[dict[str, object]] = []
        for prop in briefing.proposals:
            cite_views = []
            comparison = {}
            for cite in prop.citations:
                doc_id = str(cite.get("document_id") or "")
                tok = tokens_by_doc.get(doc_id, "")
                support = str(cite.get("support_token") or "")
                href = f"/matters/{matter.slug}/sources/{tok}" if tok else ""
                if tok and re.fullmatch(r"[0-9a-f]{40}", support):
                    href = _query_href(f"/matters/{matter.slug}", support=support) + "#support-pane"
                if tok and "right" not in comparison:
                    side = "right" if "left" in comparison else "left"
                    comparison[side] = tok
                    page = re.fullmatch(r"Page (\d+)", str(cite.get("location") or ""))
                    if page:
                        comparison[f"{side}_unit"] = int(page[1])
                    if support:
                        comparison[f"{side}_support"] = support
                cite_views.append({
                    "source_name": str(cite.get("source_name") or doc_id),
                    "location": str(cite.get("location") or ""),
                    "href": href,
                })
            compare_href = _query_href(f"/matters/{matter.slug}/compare", **comparison) if comparison else ""
            enriched_proposals.append({
                "proposal_id": prop.proposal_id,
                "category": prop.category,
                "label": prop.label,
                "title": prop.title,
                "detail": prop.detail,
                "disclosure_note": prop.disclosure_note,
                "citations": cite_views,
                "compare_href": compare_href,
                "already_saved": f"triage:{prop.proposal_id}" in saved_keys,
                "receipt": prop.receipt,
                "search_href": _query_href(f"/matters/{matter.slug}/exact-search", search=1, advanced=1,
                                           q=prop.search_query) if prop.search_query else "",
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
                "ocr_candidates": ocr_candidates, "ocr_count": ocr_count, "ocr_offset": ocr_offset,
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
        offset: int = Form(0, ge=0),
    ):
        context = auth_context(request)
        matter = authorized_matter(request, slug)
        backend = WorkbenchToolBackend(bench, actor_id=context.principal_id)
        store = bench.source_store(matter)
        try:
            with store.mutation_guard():
                briefing = build_discovery_triage_briefing(backend, matter.matter_id, limit=50, offset=offset)
                matched = next((p for p in briefing.proposals if p.proposal_id == proposal_id), None)
                if matched is None:
                    raise HTTPException(404, "Triage item was not found in this matter's current scan.")
                refs: list[dict[str, object]] = []
                seen_tokens: set[str] = set()
                for cite in matched.citations:
                    doc_id = str(cite.get("document_id") or "")
                    try:
                        doc = store.get(doc_id)
                        if not cite.get("support_token") and not cite.get("excerpt_digest"):
                            continue
                        backend.verify_original(matter.matter_id, doc_id)
                        ref = _reference_for_citation(bench, matter, store, doc, cite)
                    except (KeyError, ValueError, OSError) as exc:
                        raise HTTPException(409, "The source changed. Refresh triage before saving.") from exc
                    if ref is None or ref["support_token"] != cite.get("support_token"):
                        raise HTTPException(409, "The passage changed. Refresh triage before saving.")
                    if str(ref["support_token"]) not in seen_tokens:
                        seen_tokens.add(str(ref["support_token"]))
                        refs.append(ref)
                item_type = "issue" if matched.category in {"discovery_demand", "disclosure_review"} else "note"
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
                f"/matters/{matter.slug}/triage", offset=offset,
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

        # Do not poll again while the prior status is still buffered by HTTP
        # middleware. The outer ASGI send acknowledges delivery or revocation.
        event_sent = request.state.event_sent = asyncio.Event()

        async def event_stream():
            last_signature = None
            last_ping = time.monotonic()
            deadline = last_ping + 180.0
            live_matter = matter
            current = initial_job
            first_iteration = True
            while not getattr(request.state, "event_stream_closed", False):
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
                    event_sent.clear()
                    yield f"event: status\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"
                    await event_sent.wait()
                    if getattr(request.state, "event_stream_closed", False):
                        break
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

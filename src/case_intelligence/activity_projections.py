"""Activity projections for the local review workspace."""
from __future__ import annotations

from typing import Mapping, Sequence
from urllib.parse import parse_qs, urlencode
from fastapi import HTTPException, Request
from .answer_presentation import answer_failure_notice
from .identity import AuthContext
from .evidence_contracts import format_timestamp
from .source_admission import (
    LOAD_FILE_COMPLETION_MESSAGE,
    display_load_file_reason,
    is_stored_load_file,
)
from .upload_contracts import MAX_UPLOAD_CHUNK_BYTES, is_media_type
from .store_records import AnswerJobRecord, MatterRecord, UploadItemRecord


def build_activity_projections(
    *, ANSWER_STAGE_LABELS, _READER_STATE_KEYS, _entity_context_href, _query_url,
    _source_review_return_href, auth_context, bench,
):
    def upload_projection(
        matter: MatterRecord,
        session,
        items: Sequence[UploadItemRecord],
    ) -> dict[str, object]:
        store = bench.source_store(matter)
        collection = bench.workspace.source_collection(
            matter.matter_id, session.collection_id
        )
        received_bytes = sum(item.received_size for item in items)
        queued = sum(item.state == "queued" for item in items)
        failed = sum(item.state in {"failed", "cancelled"} for item in items)
        projected_items: list[dict[str, object]] = []
        for item in items:
            display_message = item.message
            if item.state == "failed" and is_stored_load_file("upload", item.media_type, item.display_name):
                display_message = display_load_file_reason(item.message)
            work_state = item.state
            work_stage = display_message or "Waiting for upload"
            work_progress = (
                item.received_size / item.expected_size if item.expected_size else 0.0
            )
            review_url = ""
            media_source = is_media_type(item.media_type)
            if item.document_id:
                try:
                    document = store.get(item.document_id)
                    review_url = (
                        f"/matters/{matter.slug}/sources/{store.action_token(document)}"
                    )
                    if media_source:
                        job = bench.workspace.media_job(
                            matter.matter_id,
                            document.document_id,
                            document.version_id,
                        )
                        if job is not None:
                            work_state = (
                                "processing"
                                if job.state == "running"
                                else "queued"
                                if job.state == "queued"
                                else "ready"
                                if job.state in {"succeeded", "degraded"}
                                else "attention"
                            )
                            work_stage = job.stage
                            work_progress = job.progress
                    else:
                        job = bench.workspace.ingest_job(
                            matter.matter_id, document.document_id
                        )
                        if job is not None:
                            work_state = (
                                "processing"
                                if job.state == "running"
                                else "queued"
                                if job.state == "queued"
                                else "ready"
                                if job.state == "succeeded"
                                else "attention"
                            )
                            work_stage = job.stage
                            work_progress = (
                                job.completed_units / job.total_units
                                if job.total_units
                                else 0.0
                            )
                    if document.state == "ready":
                        stored_only = is_stored_load_file(document.origin, document.media_type, document.display_name)
                        if not stored_only or job is None or job.state == "succeeded":
                            work_state = "attention" if stored_only else "ready"
                            work_stage = LOAD_FILE_COMPLETION_MESSAGE if stored_only else document.processing_stage or "Searchable"
                            work_progress = 1.0
                    elif document.state == "playback_only":
                        work_state = "playback_only"
                        work_stage = "Available for playback"
                        work_progress = 1.0
                    elif document.state in {"failed", "needs_ocr"}:
                        work_state = "attention"
                        work_stage = document.processing_stage or "Needs attention"
                    elif document.state in {"changed", "missing"}:
                        work_state = "attention"
                        work_stage = document.message or "Source unavailable"
                except KeyError:
                    work_state = "attention"
                    work_stage = "Source status unavailable"
            if item.state in {"failed", "cancelled"}:
                work_state = "attention"
                work_stage = display_message or "Upload needs attention"
            projected_items.append(
                {
                    "upload_item_id": item.upload_item_id,
                    "ordinal": item.ordinal,
                    "display_name": item.display_name,
                    "relative_path": item.relative_path,
                    "media_type": item.media_type,
                    "expected_size": item.expected_size,
                    "received_size": item.received_size,
                    "state": item.state,
                    "message": display_message,
                    "is_media": media_source,
                    "work_state": work_state,
                    "work_stage": work_stage,
                    "work_progress": max(0.0, min(float(work_progress), 1.0)),
                    "review_url": review_url,
                    "chunk_url": (
                        f"/matters/{matter.slug}/upload-sessions/"
                        f"{session.upload_session_id}/items/{item.upload_item_id}"
                    ),
                    "finalize_url": (
                        f"/matters/{matter.slug}/upload-sessions/"
                        f"{session.upload_session_id}/items/{item.upload_item_id}/finalize"
                    ),
                }
            )
        processing_count = sum(
            item["work_state"] in {"queued", "processing"}
            for item in projected_items
        )
        ready_count = sum(item["work_state"] == "ready" for item in projected_items)
        attention_count = sum(
            item["work_state"] == "attention" for item in projected_items
        )
        review_ready = bool(projected_items) and all(
            item["state"] in {"queued", "failed", "cancelled"}
            for item in projected_items
        )
        primary_review_url = (
            str(projected_items[0]["review_url"])
            if len(projected_items) == 1 and projected_items[0]["review_url"]
            else ""
        )
        return {
            "upload_session_id": session.upload_session_id,
            "state": session.state,
            "collection_id": session.collection_id,
            "collection_name": collection.name,
            "item_count": session.item_count,
            "total_bytes": session.total_bytes,
            "received_bytes": received_bytes,
            "queued_count": queued,
            "failed_count": failed,
            "processing_count": processing_count,
            "ready_count": ready_count,
            "attention_count": attention_count,
            "playback_only_count": sum(item["work_state"] == "playback_only" for item in projected_items),
            "work_complete": processing_count == 0 and session.state in {"complete", "partial"},
            "review_ready": review_ready,
            "contains_media": any(item["is_media"] for item in projected_items),
            "primary_review_url": primary_review_url,
            "chunk_bytes": MAX_UPLOAD_CHUNK_BYTES,
            "status_url": (
                f"/matters/{matter.slug}/upload-sessions/{session.upload_session_id}"
            ),
            "cancel_url": (
                f"/matters/{matter.slug}/upload-sessions/{session.upload_session_id}/cancel"
            ),
            "library_url": _query_url(
                f"/matters/{matter.slug}/setup",
                view="list",
                collection=session.collection_id,
            ),
            "items": projected_items,
        }

    def upload_delta_projection(
        matter: MatterRecord,
        session,
        item: UploadItemRecord,
    ) -> dict[str, object]:
        """Return one changed item plus database-native session aggregates."""

        projection = upload_projection(matter, session, (item,))
        summary = bench.workspace.upload_session_summary(
            matter.matter_id, session.actor_id, session.upload_session_id
        )
        projection.update(summary)
        projection["delta"] = True
        projection["primary_review_url"] = (
            str(projection["items"][0]["review_url"])
            if session.item_count == 1 and projection["items"][0]["review_url"]
            else ""
        )
        return projection

    def upload_compact_projection(
        matter: MatterRecord, session
    ) -> dict[str, object]:
        """Return bounded polling state regardless of upload-session size."""

        projection = upload_projection(matter, session, ())
        projection.update(
            bench.workspace.upload_session_summary(
                matter.matter_id, session.actor_id, session.upload_session_id
            )
        )
        projection["delta"] = True
        return projection

    def media_activity_projection(matter: MatterRecord) -> dict[str, object]:
        jobs = bench.workspace.media_jobs_for_matter(matter.matter_id)
        summaries = bench.workspace.media_summaries_for_matter(matter.matter_id)
        active_jobs = [job for job in jobs if job.state in {"queued", "running"}]
        attention_jobs = [job for job in jobs if job.display_state in {"failed", "needs_review"}]
        ready_jobs = [job for job in jobs if job.state in {"succeeded", "degraded"}]
        active_summaries = [
            summary
            for summary in summaries
            if summary.state in {"queued", "running", "stale"}
        ]
        attention_summaries = [
            summary for summary in summaries if summary.state == "failed"
        ]
        active_source_ids = {
            item.document_id for item in (*active_jobs, *active_summaries)
        }
        attention_source_ids = {
            item.document_id for item in (*attention_jobs, *attention_summaries)
        }
        projected: list[dict[str, object]] = []
        projected_ids: set[str] = set()

        for job in (*active_jobs, *attention_jobs):
            try:
                row = bench.workspace.source_catalog_record(
                    matter.matter_id, job.document_id
                )
                if row.version_id != job.source_version_id:
                    continue
            except KeyError:
                continue
            projected.append(
                {
                    "document_id": job.document_id,
                    "state": job.display_state,
                    "stage": job.stage,
                    "progress": job.progress,
                    "message": job.message,
                    "source_name": row.display_name,
                    "review_url": f"/matters/{matter.slug}/sources/{row.action_token}",
                    "updated_at": job.updated_at,
                }
            )
            projected_ids.add(job.document_id)
            if len(projected) >= 25:
                break

        for summary in (*active_summaries, *attention_summaries):
            if len(projected) >= 25 or summary.document_id in projected_ids:
                continue
            try:
                row = bench.workspace.source_catalog_record(
                    matter.matter_id, summary.document_id
                )
                if row.version_id != summary.source_version_id:
                    continue
            except KeyError:
                continue
            if summary.state == "failed":
                stage = "Transcript overview needs attention"
                message = summary.message
            elif summary.state == "stale":
                stage = "Refreshing transcript overview"
                message = "The reviewed transcript changed; a current overview is queued."
            else:
                stage = "Creating transcript overview"
                message = "The transcript is searchable while its orientation overview is created."
            projected.append(
                {
                    "document_id": summary.document_id,
                    "state": summary.state,
                    "stage": stage,
                    "progress": 0.99 if summary.state == "running" else 0.98,
                    "message": message,
                    "source_name": row.display_name,
                    "review_url": f"/matters/{matter.slug}/sources/{row.action_token}",
                    "updated_at": summary.updated_at,
                }
            )
            projected_ids.add(summary.document_id)

        if not projected and ready_jobs:
            job = max(ready_jobs, key=lambda item: item.updated_at)
            try:
                row = bench.workspace.source_catalog_record(
                    matter.matter_id, job.document_id
                )
                if row.version_id == job.source_version_id:
                    projected.append(
                        {
                            "document_id": job.document_id,
                            "state": job.state,
                            "stage": job.stage,
                            "progress": job.progress,
                            "message": job.message,
                            "source_name": row.display_name,
                            "review_url": f"/matters/{matter.slug}/sources/{row.action_token}",
                            "updated_at": job.updated_at,
                        }
                    )
            except KeyError:
                pass
        return {
            "active_count": len(active_source_ids),
            "attention_count": len(attention_source_ids),
            "ready_count": len(ready_jobs),
            "total_count": len(jobs),
            "items": projected,
            "status_url": f"/matters/{matter.slug}/media-activity",
            "library_url": _query_url(
                f"/matters/{matter.slug}/setup", view="list", kind="AUDIO"
            ),
        }

    def source_catalog_href(matter: MatterRecord, row, locator: int = 0) -> str:
        base = f"/matters/{matter.slug}/sources/{row.action_token}"
        if row.kind in {"AUDIO", "VIDEO"}:
            return _query_url(base, start_ms=str(locator) if locator else "")
        return _query_url(base, unit=str(max(locator, 1)) if locator else "")

    def source_catalog_projection(
        matter: MatterRecord, row, *, locator: int = 0
    ) -> dict[str, object]:
        if row.kind in {"AUDIO", "VIDEO"} and locator:
            position = format_timestamp(locator)
        elif locator:
            position = f"Section {locator}"
        else:
            position = row.count_label
        return {
            "object_id": row.document_id,
            "kind": row.kind,
            "title": row.display_name,
            "detail": f"{row.collection_name} · {position}",
            "state": row.state_label,
            "tone": row.tone,
            "review_state": row.review_state,
            "href": source_catalog_href(matter, row, locator),
            "action_token": row.action_token,
        }

    def source_browser_projection(matter, document_id: str, browse: str, origin: str = "",
                                  reader_state: Mapping[str, object] | None = None):
        origin = _source_review_return_href(matter.slug, origin)
        # Context is data, never a redirect URL; only library filters are accepted.
        try:
            parsed = parse_qs(browse, max_num_fields=20)
            values = {key: items[0] for key, items in parsed.items() if key in {
                "q", "status", "kind", "review", "collection", "source_set", "folder",
                "same_content", "matching_only", "sort", "page_size", "page", "folder_page"}}
            page = min(max(int(values.get("page", "1")), 1), 100_000)
            size = int(values.get("page_size", "50"))
            folder_page = min(max(int(values.get("folder_page", "1")), 1), 100_000)
        except ValueError as exc:
            raise HTTPException(400, "Invalid source browsing context") from exc
        options = dict(view="list", query=values.get("q", ""), status=values.get("status", ""),
            kind=values.get("kind", ""), review=values.get("review", ""),
            collection_id=values.get("collection", ""), source_set_id=values.get("source_set", ""),
            folder=values.get("folder", ""), same_content=values.get("same_content", ""),
            matching_only=values.get("matching_only", "").lower() in {"true", "1"},
            sort=values.get("sort", "oldest"), page_size=size)
        library = bench.source_library(matter, page=page, **options)
        position = bench.workspace.source_catalog_position(matter.matter_id, document_id,
            query_key=library.query.casefold(), tone=library.status, kind=library.kind,
            review_state=library.review, collection_id=library.collection_id,
            source_set_id=library.source_set_id, folder=library.folder,
            same_content=library.same_content, matching_only=library.matching_only, sort=library.sort)
        if position is not None and (position - 1) // library.page_size + 1 != library.page:
            library = bench.source_library(matter, page=(position - 1) // library.page_size + 1, **options)
        values = dict(view="list", page=str(library.page), page_size=str(library.page_size),
            folder_page=str(folder_page), sort=library.sort, q=library.query,
            status=library.status, kind=library.kind, review=library.review,
            collection=library.collection_id, source_set=library.source_set_id, folder=library.folder,
            same_content=library.same_content, matching_only="true" if library.matching_only else "")
        values = {key: value for key, value in values.items() if value}
        encoded = urlencode(values)
        def item(row, target_page):
            context = urlencode({**values, "page": str(target_page)})
            return dict(title=row.name, token=row.action_token, path=row.relative_path,
                href=_query_url(f"/matters/{matter.slug}/sources/{row.action_token}", browse=context, entity_return_to=origin))
        items = [item(row, library.page) for row in library.items]
        index = next((i for i, row in enumerate(library.items) if row.document_id == document_id), None)
        previous = following = None
        if index is not None:
            if index:
                previous = items[index - 1]
            elif library.page > 1:
                adjacent = bench.source_library(matter, page=library.page - 1, **options)
                if adjacent.items:
                    previous = item(adjacent.items[-1], adjacent.page)
            if index + 1 < len(items):
                following = items[index + 1]
            elif library.page < library.total_pages:
                adjacent = bench.source_library(matter, page=library.page + 1, **options)
                if adjacent.items:
                    following = item(adjacent.items[0], adjacent.page)
        scope_labels = [label for label in (library.status, library.kind, library.review) if label]
        if library.collection_id:
            scope_labels.insert(0, bench.workspace.source_collection(matter.matter_id, library.collection_id).name)
        if library.source_set_id:
            scope_labels.append(bench.workspace.source_set(matter.matter_id, library.source_set_id).name)
        # Folder steps keep the open source and re-scope only the queue, with the
        # library's own exact folder boundaries and filters.
        current_token = bench.source_store(matter).action_token(bench.source_store(matter).get(document_id))
        # The reader's own position, find and transcript state are kept as-is.
        kept = {key: str(value) for key, value in (reader_state or {}).items()
                if key in _READER_STATE_KEYS and value not in (None, "", 0)}
        def folder_href(folder):
            scoped = {key: value for key, value in {**values, "folder": folder}.items()
                      if value and key not in {"page", "folder_page"}}
            return _query_url(f"/matters/{matter.slug}/sources/{current_token}",
                **kept, browse=urlencode(scoped), entity_return_to=origin)
        child_folders = bench.workspace.source_catalog_folders(matter.matter_id,
            folder=library.folder, query_key=library.query.casefold(), tone=library.status,
            kind=library.kind, review_state=library.review, collection_id=library.collection_id,
            source_set_id=library.source_set_id, same_content=library.same_content,
            matching_only=library.matching_only, limit=20, offset=0)
        folders = dict(
            current=library.folder,
            parent_href=folder_href(library.folder.rpartition("/")[0]) if library.folder else None,
            all_href=folder_href("") if library.folder else None,
            items=[dict(name=folder.name, count=folder.source_count, href=folder_href(folder.path))
                   for folder in child_folders.items],
            more=child_folders.total > len(child_folders.items))
        return dict(items=items, previous=previous, next=following, library=library,
            scope_labels=scope_labels, folders=folders,
            context=encoded, position=position,
            library_href=_query_url(f"/matters/{matter.slug}/setup", **values) + "#source-library")

    def matter_resume_projection(
        matter: MatterRecord, context: AuthContext
    ) -> tuple[dict[str, object], ...]:
        """Resolve bounded, content-free activity records into current safe links."""

        try:
            activities = bench.workspace.recent_matter_activities(
                matter.matter_id, context.principal_id, limit=12
            )
        except KeyError:
            return ()
        conversations = {
            item.conversation_id: item
            for item in bench.workspace.conversation_summaries(matter.matter_id)
        }
        projected: list[dict[str, object]] = []
        for activity in activities:
            item: dict[str, object] | None = None
            if activity.activity_kind == "source":
                try:
                    source = bench.workspace.source_catalog_record(
                        matter.matter_id, activity.object_id
                    )
                except KeyError:
                    continue
                item = source_catalog_projection(
                    matter, source, locator=activity.locator
                )
                item["category"] = "Source review"
            elif activity.activity_kind == "conversation":
                conversation = conversations.get(activity.object_id)
                if conversation is None or conversation.state != "active":
                    continue
                item = {
                    "object_id": conversation.conversation_id,
                    "kind": "CONVERSATION",
                    "title": conversation.title,
                    "detail": (
                        f"{conversation.message_count} message"
                        f"{'s' if conversation.message_count != 1 else ''}"
                    ),
                    "href": _query_url(
                        f"/matters/{matter.slug}",
                        conversation=conversation.conversation_id,
                    )
                    + "#evidence-conversation",
                    "category": "Conversation",
                    "tone": "ready",
                }
            elif activity.activity_kind == "notebook":
                item = {
                    "object_id": "notebook",
                    "kind": "NOTE",
                    "title": "Case notes",
                    "detail": "Working observations and cited notes",
                    "href": f"/matters/{matter.slug}/notebook",
                    "category": "Work product",
                    "tone": "ready",
                }
            elif activity.activity_kind == "analysis":
                item = {
                    "object_id": "review-map",
                    "kind": "ANALYSIS",
                    "title": "Review map",
                    "detail": "People, places, dates, and comparisons",
                    "href": f"/matters/{matter.slug}/analysis",
                    "category": "Work product",
                    "tone": "ready",
                }
            elif activity.activity_kind == "report":
                if activity.object_id == "reports":
                    title = "Reports"
                    href = f"/matters/{matter.slug}/reports"
                else:
                    try:
                        report = bench.workspace.report(
                            matter.matter_id, activity.object_id
                        )
                    except KeyError:
                        continue
                    title = report.title
                    href = _query_url(
                        f"/matters/{matter.slug}/reports", report=report.report_id
                    )
                item = {
                    "object_id": activity.object_id,
                    "kind": "REPORT",
                    "title": title,
                    "detail": "Draft work product",
                    "href": href,
                    "category": "Work product",
                    "tone": "ready",
                }
            if item is not None:
                item["updated_at"] = activity.updated_at
                projected.append(item)
        return tuple(projected)

    def answer_projection(
        request: Request, matter: MatterRecord, job: AnswerJobRecord
    ) -> dict[str, object]:
        context = auth_context(request)
        job = bench.workspace.get_answer_job(
            matter.matter_id, context.principal_id, job.job_id
        )
        stage_label = ANSWER_STAGE_LABELS[job.stage]
        if job.state == "running" and job.stage == "queued":
            stage_label = "Starting your answer"
        workspace_url = _query_url(
            f"/matters/{matter.slug}", conversation=job.conversation_id
        ) + "#latest"
        conversation = bench.workspace.get_conversation(
            matter.matter_id, job.conversation_id
        )
        fragment_url = _query_url(
            f"/matters/{matter.slug}/assistant", conversation=job.conversation_id
        )
        projected = {
            "job_id": job.job_id,
            "conversation_id": job.conversation_id,
            "conversation_title": conversation.title,
            "state": job.state,
            "stage": job.stage,
            "stage_label": stage_label,
            "message": answer_failure_notice(job.message),
            "queue_position": bench.workspace.answer_queue_position(
                matter.matter_id, context.principal_id, job.job_id
            ),
            "attempts": job.attempts,
            "created_at": job.created_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "can_cancel": job.state in {"queued", "running"},
            "can_retry": job.state in {"failed", "cancelled"},
            "status_url": f"/matters/{matter.slug}/answer-jobs/{job.job_id}",
            "result_url": f"/matters/{matter.slug}/answer-jobs/{job.job_id}/result",
            "cancel_url": f"/matters/{matter.slug}/answer-jobs/{job.job_id}/cancel",
            "retry_url": f"/matters/{matter.slug}/answer-jobs/{job.job_id}/retry",
            "workspace_url": workspace_url,
            "fragment_url": fragment_url,
            "open_url": _query_url(
                f"/matters/{matter.slug}", conversation=job.conversation_id
            )
            + "#evidence-conversation",
            "events": [
                {
                    "ordinal": event.ordinal,
                    "state": event.state,
                    "stage": event.stage,
                    "stage_label": ANSWER_STAGE_LABELS[event.stage],
                    "message": answer_failure_notice(event.message),
                    "created_at": event.created_at,
                }
                for event in bench.workspace.answer_events(
                    matter.matter_id, context.principal_id, job.job_id
                )
            ],
        }

        with bench.workspace._lock:
            has_context = bench.workspace.connection.execute('SELECT 1 FROM workbench_answer_context WHERE job_id=? AND matter_id=?',
                                                             (job.job_id, matter.matter_id)).fetchone()
        projected['context_url'] = f'/matters/{matter.slug}/answer-jobs/{job.job_id}/context' if has_context else None

        origin = _source_review_return_href(matter.slug, request.query_params.get("entity_return_to", ""))
        for key in ("status_url", "result_url", "cancel_url", "retry_url", "workspace_url", "fragment_url", "open_url"):
            projected[key] = _entity_context_href(projected[key], origin)
        return projected

    return (
        answer_projection, matter_resume_projection, media_activity_projection,
        source_browser_projection, source_catalog_href, source_catalog_projection,
        upload_compact_projection, upload_delta_projection, upload_projection,
    )

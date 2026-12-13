"""Workspace projections for the local review workspace."""
from __future__ import annotations

import uuid
from typing import Mapping
from urllib.parse import urlparse
from fastapi import Request
from .answer_presentation import answer_failure_notice
from .pdf_coverage import PDF_SAVED_RESULT_NOTICE
from .identity import AuthContext
from .source_admission import LOAD_FILE_COVERAGE_MESSAGE
from .pilot_uploads import PilotStore
from .workspace_store import (
    AnswerJobRecord,
    MatterReadinessRecord,
    MatterRecord,
    ResearchJobRecord,
    ReviewRunRecord,
)


def build_workspace_projections(
    *, _query_url, _source_coverage, answer_projection, auth_context, bench, identity,
    requested_path,
):
    def matter_readiness_projection(
        matter: MatterRecord,
        record: MatterReadinessRecord | None = None,
        *, store: PilotStore | None = None,
    ) -> dict[str, object]:
        readiness = record or bench.workspace.matter_readiness(matter.matter_id)
        pending = max(0, readiness.attention_count - readiness.playback_only_count)
        badge = [f"{readiness.searchable_count:,} of {readiness.total_count:,} searchable"]
        if readiness.processing_count:
            badge.append(f"{readiness.processing_count:,} processing")
        if readiness.playback_only_count:
            badge.append(f"{readiness.playback_only_count:,} playback only")
        if readiness.stored_only_count:
            badge.append(f"{readiness.stored_only_count:,} saved only")
        if pending:
            badge.append(f"{pending:,} need attention")
        elif readiness.partial_query and not readiness.playback_only_count and not readiness.stored_only_count:
            badge.append("Extraction limits")
        recording_hold_only = (
            readiness.state == "attention" and readiness.attention_count > 0 and
            readiness.playback_only_count + readiness.recording_review_count == readiness.attention_count
        )
        load_files_only = readiness.total_count > 0 and readiness.stored_only_count == readiness.total_count
        if readiness.state == "empty":
            headline = "Add sources to begin"
            summary = "Upload the records you want Exculpata to prepare for review."
            guidance = "Add sources before searching or asking questions."
            action_label = "Add sources"
            action_url = f"/matters/{matter.slug}/setup"
        elif readiness.state == "preparing":
            headline = "Preparing your matter"
            summary = (
                f"{readiness.searchable_count:,} of {readiness.total_count:,} sources "
                f"searchable · {readiness.processing_count:,} still processing"
            )
            if readiness.attention_count:
                summary += f" · {readiness.attention_count:,} need attention"
            guidance = (
                "Wait until preparation is complete before asking questions "
                "across the full record."
            )
            action_label = "View processing details"
            action_url = ""
        elif load_files_only:
            headline = "Load files saved"
            summary = f"0 of {readiness.total_count:,} sources searchable · {readiness.stored_only_count:,} saved only"
            guidance = LOAD_FILE_COVERAGE_MESSAGE
            action_label = "Add searchable sources"
            action_url = f"/matters/{matter.slug}/setup"
        elif recording_hold_only:
            headline = "Sources available for review"
            summary = (
                f"{readiness.searchable_count:,} of {readiness.total_count:,} sources searchable · "
                f"{readiness.playback_only_count:,} playback only · "
                f"{readiness.recording_review_count:,} awaiting a recording decision"
            )
            guidance = "You can play and review recordings. Search and answers require a transcript."
            action_label = "Review recordings" if readiness.recording_review_count else "Open recordings"
            action_url = f"/matters/{matter.slug}/setup?view=list&status=attention#source-library"
        elif readiness.state == "attention":
            if readiness.can_query:
                headline = "Review available with exclusions"
                summary = (
                    f"{readiness.searchable_count:,} of {readiness.total_count:,} sources "
                    f"searchable · {readiness.attention_count:,} excluded"
                )
                guidance = str(_source_coverage(readiness)["notice"])
            else:
                headline = "Preparation needs attention"
                summary = (
                    f"0 of {readiness.total_count:,} sources searchable · "
                    f"{readiness.attention_count:,} need attention"
                )
                guidance = (
                    "No source is searchable yet. Retry or remove an affected "
                    "source to begin search and conversation."
                )
                if readiness.stored_only_count:
                    guidance = str(_source_coverage(readiness)["notice"]) + " Review other sources or add searchable sources to use search and questions."
            action_label = "Review issues"
            action_url = _query_url(
                f"/matters/{matter.slug}/setup", view="list", status="attention"
            ) + "#source-library"
        else:
            headline = "Ready for questions"
            summary = f"All {readiness.total_count:,} sources are searchable."
            guidance = "You can now ask questions across the full record."
            action_label = "View sources"
            action_url = f"/matters/{matter.slug}/setup?view=list#source-library"

        if (readiness.email_count or readiness.pdf_count) and readiness.state == "ready":
            summary = (
                "1 source has searchable text." if readiness.searchable_count == 1
                else f"{readiness.searchable_count:,} sources have searchable text."
            )
            guidance = str(_source_coverage(readiness)["notice"])

        active_work = tuple(
            item
            for item in (
                {
                    "key": "uploading",
                    "label": "Uploading",
                    "count": readiness.uploading_count,
                },
                {
                    "key": "extracting",
                    "label": "Reading & OCR",
                    "count": readiness.extracting_count,
                },
                {
                    "key": "transcribing",
                    "label": "Transcribing",
                    "count": readiness.transcribing_count,
                },
                {
                    "key": "indexing",
                    "label": "Preparing source search",
                    "count": readiness.indexing_count,
                },
            )
            if int(item["count"])
        )

        def stage(
            key: str,
            label: str,
            description: str,
            completed: int,
            *,
            working: int = 0,
        ) -> dict[str, object]:
            if readiness.total_count == 0:
                state = "waiting"
            elif completed >= readiness.total_count:
                state = "complete"
            elif working:
                state = "working"
            elif recording_hold_only:
                state = "review"
            elif readiness.attention_count:
                state = "attention"
            elif completed:
                # A downstream stage can already contain completed sources
                # while the rest of a large intake is still arriving.
                state = "working"
            else:
                state = "waiting"
            return {
                "key": key,
                "label": label,
                "description": description,
                "completed": completed,
                "total": readiness.total_count,
                "count_label": f"{completed:,} of {readiness.total_count:,}",
                "state": state,
                "state_label": {
                    "waiting": "Waiting",
                    "working": "Working",
                    "complete": "Complete",
                    "attention": "Needs attention",
                    "review": "Playback only" if not readiness.recording_review_count else "Awaiting review",
                }[state],
            }

        stages = (
            stage(
                "saved",
                "Saved",
                "Securely received by this matter.",
                readiness.saved_count,
                working=readiness.uploading_count,
            ),
            stage(
                "text",
                "Text, OCR & transcripts",
                "Reading documents and transcribing recordings.",
                readiness.extracted_count,
                working=readiness.extracting_count + readiness.transcribing_count,
            ),
            stage(
                "index",
                "Source search",
                "Building word and meaning search.",
                readiness.searchable_count,
                working=readiness.indexing_count,
            ),
            stage(
                "ready",
                "Ready for questions",
                "Available to grounded search and conversation.",
                readiness.searchable_count,
                working=readiness.processing_count,
            ),
        )
        overview_note = ""
        if readiness.overview_processing_count:
            overview_note = (
                f"{readiness.overview_processing_count:,} media overview"
                f"{'s are' if readiness.overview_processing_count != 1 else ' is'} still "
                "being prepared; searchable transcripts remain available."
            )
        elif readiness.overview_attention_count:
            overview_note = (
                f"{readiness.overview_attention_count:,} optional media overview"
                f"{'s need' if readiness.overview_attention_count != 1 else ' needs'} attention; "
                "this does not remove searchable transcripts."
            )
        coverage = _source_coverage(readiness)
        discovery = {"label": "", "href": "", "working": False}
        if readiness.total_count:
            progress = bench.automatic_discovery_progress(matter, store=store)
            attention = progress["sources_attention"] if progress else 0
            # Sources needing attention are counted independently of pending
            # work, so incomplete coverage stays visible even while work remains.
            if progress and progress["budget_reached"]:
                # Nothing more can commit until space is freed; never show this as active work.
                discovery = {
                    "label": "Finding people and dates paused · suggestion storage limit reached",
                    "href": f"/matters/{matter.slug}/entities",
                    "working": False,
                }
            elif progress and progress["sources_complete"] + attention < progress["sources_ready"]:
                discovery = {
                    "label": (
                        f"Finding people and dates · {progress['sources_complete']:,} of "
                        f"{progress['sources_ready']:,} sources"
                        + (f" · {attention:,} need{'s' if attention == 1 else ''} attention" if attention else "")
                    ),
                    "href": f"/matters/{matter.slug}/entities",
                    "working": True,
                }
            elif attention:
                discovery = {
                    "label": (
                        f"Finding people and dates needs attention · {attention:,} "
                        f"source{'' if attention == 1 else 's'}"
                    ),
                    "href": f"/matters/{matter.slug}/entities",
                    "working": False,
                }
            elif progress and progress["suggested"]:
                discovery = {
                    "label": (
                        f"{progress['suggested']:,} suggested "
                        f"{'person, thing or date' if progress['suggested'] == 1 else 'people, things and dates'}"
                        " to review"
                    ),
                    "href": f"/matters/{matter.slug}/entities",
                    "working": False,
                }
        return {
            "discovery": discovery,
            "badge": " · ".join(badge),
            "state": "review" if recording_hold_only else readiness.state,
            "recording_review_count": readiness.recording_review_count,
            "playback_only_count": readiness.playback_only_count,
            "stored_only_count": readiness.stored_only_count,
            "can_query": readiness.can_query,
            "partial_query": readiness.partial_query,
            "excluded_count": int(coverage["excluded_count"]),
            "coverage_notice": str(coverage["notice"]),
            "pdf_presentation_notice": PDF_SAVED_RESULT_NOTICE,
            "headline": headline,
            "summary": summary,
            "guidance": guidance,
            "action_label": action_label,
            "action_url": action_url,
            "total_count": readiness.total_count,
            "saved_count": readiness.saved_count,
            "extracted_count": readiness.extracted_count,
            "searchable_count": readiness.searchable_count,
            "processing_count": readiness.processing_count,
            "attention_count": readiness.attention_count,
            "progress_percent": readiness.progress_percent,
            "active_work": active_work,
            "stages": stages,
            "overview_processing_count": readiness.overview_processing_count,
            "overview_attention_count": readiness.overview_attention_count,
            "overview_note": overview_note,
            "updated_at": readiness.updated_at,
            "status_url": f"/matters/{matter.slug}/processing-status",
            "sources_url": f"/matters/{matter.slug}/setup?view=list#source-library",
            "poll_after_ms": 2_000 if readiness.state == "preparing" else 8_000,
        }

    DEFAULT_ASSISTANT_SUGGESTIONS = {
        "heading": "Suggested questions",
        "scope": "",
        "hint": "Fills the question box; nothing is sent until you choose Send. "
                "Searches all searchable sources unless you choose a scope below.",
        "questions": (
            ("Summarize the records", "Summarize the records in this matter."),
            ("Find people and organizations", "Which people and organizations are mentioned in these records?"),
            ("Review dates and events", "What dates and events should I review first?"),
        ),
    }
    SOURCE_ASSISTANT_SUGGESTIONS = {
        "heading": "Suggested for this source",
        "scope": "source",
        "hint": "Fills the question box and limits your next question to this source; "
                "nothing is sent until you choose Send.",
        "questions": (
            ("Summarize this source", "Summarize this source."),
            ("Who and what appears here", "Which people, organizations and things appear in this source?"),
            ("What dates appear here", "Which dates appear in this source, and what happened on each?"),
        ),
    }

    def assistant_suggestions(matter: MatterRecord, page: str) -> dict[str, object]:
        """Suggested questions for the page the reviewer has open.

        Suggestions only fill the question box. On an open, ready source they
        ask about that source, and choosing one first limits the next question
        to it through the existing single-source scope.
        """
        prefix = f"/matters/{matter.slug}/sources/"
        path = urlparse(page).path
        if path.startswith(prefix):
            token = path[len(prefix):].split("/", 1)[0]
            try:
                document = bench.source_store(matter).get_by_action_token(token)
            except (KeyError, OSError, RuntimeError):
                document = None
            if document is not None and document.state == "ready":
                return SOURCE_ASSISTANT_SUGGESTIONS
        return DEFAULT_ASSISTANT_SUGGESTIONS

    def assistant_context(
        request: Request,
        matter: MatterRecord,
        context: AuthContext,
        *,
        membership_present: bool,
        readiness: Mapping[str, object],
    ) -> dict[str, object] | None:
        if not membership_present:
            return None
        conversations = bench.workspace.conversations(
            matter.matter_id, include_archived=False
        )
        if not conversations:
            return None
        conversation_summaries = tuple(
            item
            for item in bench.workspace.conversation_summaries(matter.matter_id)
            if item.state == "active"
        )
        requested_conversation = request.query_params.get("conversation", "")
        conversation = next(
            (
                item
                for item in conversations
                if item.conversation_id == requested_conversation
            ),
            conversations[0],
        )
        conversation_choices = conversation_summaries[:20]
        if not any(
            item.conversation_id == conversation.conversation_id
            for item in conversation_choices
        ):
            selected_summary = next(
                item
                for item in conversation_summaries
                if item.conversation_id == conversation.conversation_id
            )
            conversation_choices = (*conversation_choices, selected_summary)
        latest_job = bench.workspace.latest_answer_job(
            matter.matter_id,
            conversation.conversation_id,
            context.principal_id,
        )
        projected_job = (
            answer_projection(request, matter, latest_job)
            if latest_job is not None and latest_job.state != "succeeded"
            else None
        )
        requested_presentation = request.query_params.get(
            "assistant_presentation", ""
        )
        if requested_presentation in {"matter", "quick"}:
            presentation = requested_presentation
        elif request.url.path.endswith(("/research", "/full-review")):
            presentation = "quick"
        else:
            presentation = "matter"
        from .matter_context_repository import MatterContextRepository
        from .review_navigation import matter_return_path
        with bench.workspace._lock:
            saved_context = MatterContextRepository(bench.workspace.assertion_repository()).selection(matter.matter_id, context.principal_id)
        # The dock refreshes from its own fragment route, so it carries the page it
        # is shown on; only a path inside this matter is accepted.
        if request.url.path == f"/matters/{matter.slug}/assistant":
            page = request.query_params.get("assistant_from", "")
        else:
            page = request.url.path + ("?" + request.url.query if request.url.query else "")
        page = matter_return_path(matter.slug, page)
        from .workbench_proof import project_proof_messages
        recent_messages = project_proof_messages(bench, matter, context.principal_id,
            bench.workspace.messages(matter.matter_id, conversation.conversation_id)[-8:])
        from .workbench_assistant import saved_proposal_states
        return {
            "saved_context": saved_context,
            "suggestions": assistant_suggestions(matter, page),
            "matter": matter,
            "conversation": conversation,
            "conversation_choices": conversation_choices,
            "conversation_total": len(conversation_summaries),
            "messages": recent_messages,
            "proposal_states": saved_proposal_states(bench, matter.matter_id, context.principal_id, recent_messages),
            "active_answer": projected_job,
            "source_sets": bench.workspace.source_sets(matter.matter_id),
            "searchable_source_count": int(readiness["searchable_count"]),
            "matter_ready": bool(readiness["can_query"]),
            "readiness": readiness,
            "request_key": f"answer-request-{uuid.uuid4().hex}",
            "fragment_url": _query_url(
                f"/matters/{matter.slug}/assistant",
                conversation=conversation.conversation_id,
                assistant_presentation=presentation,
                assistant_from=page,
            ),
            "open_url": _query_url(
                f"/matters/{matter.slug}",
                conversation=conversation.conversation_id,
            )
            + "#evidence-conversation",
            "new_conversation_url": f"/matters/{matter.slug}/conversations",
            "presentation": presentation,
            "default_state": "collapsed" if presentation == "quick" else "open",
            "display_label": "Quick question" if presentation == "quick" else "Matter assistant",
        }

    def activity_center_projection(
        context: AuthContext, *, active_slug: str = ""
    ) -> dict[str, object]:
        """Project content-minimized work status across a member's matters."""

        active_states = {"queued", "running"}
        attention_states = {"failed", "needs_review"}
        items: list[dict[str, object]] = []
        active_count = 0
        attention_count = 0
        matters = bench.matters(context.principal_id, administrator=False)
        answers_by_matter: dict[str, list[AnswerJobRecord]] = {}
        research_by_matter: dict[str, list[ResearchJobRecord]] = {}
        reviews_by_matter: dict[str, list[ReviewRunRecord]] = {}
        for job in bench.workspace.answer_jobs_for_actor(
            context.principal_id, limit=150
        ):
            answers_by_matter.setdefault(job.matter_id, []).append(job)
        for job in bench.workspace.research_jobs_for_actor(
            context.principal_id, limit=150
        ):
            research_by_matter.setdefault(job.matter_id, []).append(job)
        for run in bench.workspace.review_runs_for_actor(
            context.principal_id, limit=150
        ):
            reviews_by_matter.setdefault(run.matter_id, []).append(run)

        def append_item(
            *,
            matter: MatterRecord,
            kind: str,
            activity_key: str,
            title: str,
            detail: str,
            state: str,
            href: str,
            updated_at: str,
        ) -> None:
            nonlocal active_count, attention_count
            if state in active_states:
                tone = "working"
                state_label = "Working" if state == "running" else "Queued"
                active_count += 1
            elif state in attention_states:
                tone = "attention"
                state_label = "Needs review" if state == "needs_review" else "Needs attention"
                attention_count += 1
            elif state == "cancelled":
                tone = "quiet"
                state_label = "Cancelled"
            elif state in {"ready", "succeeded"}:
                tone = "complete"
                state_label = "Complete" if state == "succeeded" else "Ready"
            else:
                tone = "quiet"
                state_label = state.replace("_", " ").title() or "Saved"
            items.append(
                {
                    "matter_name": matter.display_name,
                    "matter_slug": matter.slug,
                    "kind": kind,
                    "activity_key": activity_key,
                    "title": title,
                    "detail": detail,
                    "state": state,
                    "state_label": state_label,
                    "tone": tone,
                    "href": href,
                    "updated_at": updated_at,
                }
            )

        for matter in matters[:50]:
            readiness = matter_readiness_projection(matter)
            if matter.slug == active_slug or readiness["state"] in {
                "preparing",
                "attention",
            } or (readiness["state"] == "review" and readiness["recording_review_count"]):
                readiness_state = str(readiness["state"])
                append_item(
                    matter=matter,
                    kind="Source preparation",
                    activity_key=f"sources:{matter.matter_id}",
                    title=str(readiness["headline"]),
                    detail=str(readiness["summary"]),
                    state=(
                        "running"
                        if readiness_state == "preparing"
                        else "failed"
                        if readiness_state == "attention"
                        else "needs_review"
                        if readiness_state == "review" and readiness["recording_review_count"]
                        else "playback_only"
                        if readiness_state == "review"
                        else "ready"
                        if readiness_state == "ready"
                        else "saved"
                    ),
                    href=str(readiness["action_url"] or readiness["sources_url"]),
                    updated_at=str(readiness["updated_at"]),
                )

            recent_answers = answers_by_matter.get(matter.matter_id, [])[:3]
            for index, job in enumerate(recent_answers):
                if not (
                    job.state in active_states | attention_states
                    or (matter.slug == active_slug and index == 0)
                ):
                    continue
                append_item(
                    matter=matter,
                    kind="Focused answer",
                    activity_key=f"answer:{job.job_id}",
                    title="Focused answer",
                    detail=answer_failure_notice(job.message),
                    state=job.state,
                    href=_query_url(
                        f"/matters/{matter.slug}",
                        conversation=job.conversation_id,
                    )
                    + "#latest",
                    updated_at=job.updated_at,
                )

            for index, job in enumerate(
                research_by_matter.get(matter.matter_id, [])[:3]
            ):
                if not (
                    job.state in active_states | attention_states
                    or (matter.slug == active_slug and index == 0)
                ):
                    continue
                append_item(
                    matter=matter,
                    kind="Investigation",
                    activity_key=f"research:{job.job_id}",
                    title=job.title,
                    detail=job.message,
                    state=job.state,
                    href=_query_url(
                        f"/matters/{matter.slug}/research", job=job.job_id
                    ),
                    updated_at=job.updated_at,
                )

            for index, run in enumerate(
                reviews_by_matter.get(matter.matter_id, [])[:3]
            ):
                if not (
                    run.state in active_states | attention_states
                    or (matter.slug == active_slug and index == 0)
                ):
                    continue
                append_item(
                    matter=matter,
                    kind="Every-source check",
                    activity_key=f"review:{run.run_id}",
                    title=(
                        f"Every-source check · {run.snapshot_count:,} source"
                        f"{'s' if run.snapshot_count != 1 else ''}"
                    ),
                    detail=run.message,
                    state=run.state,
                    href=_query_url(
                        f"/matters/{matter.slug}/full-review",
                        criterion=run.criterion_id,
                        run=run.run_id,
                    ),
                    updated_at=run.updated_at,
                )

        items.sort(
            key=lambda item: (
                str(item["state"]) in attention_states,
                str(item["state"]) in active_states,
                str(item["updated_at"]),
            ),
            reverse=True,
        )
        visible = tuple(items[:16])
        if active_count:
            summary = (
                f"{active_count:,} background task"
                f"{'s are' if active_count != 1 else ' is'} working"
            )
            if attention_count:
                summary += f" · {attention_count:,} need attention"
        elif attention_count:
            summary = (
                f"{attention_count:,} item"
                f"{'s need' if attention_count != 1 else ' needs'} attention"
            )
        else:
            summary = "No background work is running"
        return {
            "items": visible,
            "active_count": active_count,
            "attention_count": attention_count,
            "badge_count": active_count + attention_count,
            "summary": summary,
            # Refresh quickly while work is moving, then back off. Opening the
            # drawer and readiness events still request an immediate refresh.
            "poll_after_ms": 3_000 if active_count else 30_000,
            "active_slug": active_slug,
        }

    def base_context(
        request: Request,
        active: MatterRecord | None = None,
        *,
        readiness: dict[str, object] | None = None,
        include_assistant: bool = True,
    ) -> dict[str, object]:
        from .case_lifecycle_notices import closing_notices
        context = auth_context(request)
        membership = None
        if active is not None:
            try:
                membership = bench.workspace.membership(
                    active.matter_id, context.principal_id
                )
            except KeyError:
                membership = None
        is_matter_owner = membership is not None and membership.role == "owner"
        administrator_view = bool(
            active is not None
            and membership is None
            and context.is_administrator
        )
        matters = bench.matters(
            context.principal_id,
            administrator=context.is_administrator,
        )
        matter_navigation = tuple(
            {"matter": item, "retention": bench.retention_projection(item)}
            for item in matters
        )
        active_retention = (
            bench.retention_projection(active) if active is not None else None
        )
        active_lifecycle = (
            bench.workspace.matter_lifecycle(active.matter_id)
            if active is not None
            else None
        )
        active_readiness = (
            readiness
            if readiness is not None
            else matter_readiness_projection(active)
            if active is not None
            and active_lifecycle is not None
            and active_lifecycle.state == "active"
            else None
        )
        assistant = (
            assistant_context(
                request,
                active,
                context,
                membership_present=membership is not None,
                readiness=active_readiness,
            )
            if include_assistant and active is not None and active_readiness is not None
            else None
        )
        preference = bench.workspace.principal_preference(context.principal_id)
        initial_activity_count = 0
        if active_readiness is not None and active_readiness["state"] in {
            "preparing",
            "attention",
            "review",
        } and (active_readiness["state"] != "review" or active_readiness["recording_review_count"]):
            initial_activity_count += 1
        if assistant and assistant["active_answer"]:
            initial_activity_count += 1
        return {
            "matters": matters,
            "closure_notices": closing_notices(bench.workspace, context, request.state.request_id),
            "matter_navigation": matter_navigation,
            "active_matter": active,
            "retention": active_retention,
            # Closing or recovering matters keep their own pages without matter navigation.
            "matter_navigation_available": (
                active_lifecycle is not None and active_lifecycle.state == "active"
            ),
            "assistant": assistant,
            "assistant_default": (
                str(assistant["default_state"]) if assistant else "open"
            ),
            "matter_readiness": active_readiness,
            "show_assistant_dock": bool(
                assistant is not None
                and active is not None
                and request.url.path != f"/matters/{active.slug}"
            ),
            "actor_name": context.display_name,
            "actor_initials": context.initials,
            "csrf_token": context.csrf_token,
            "theme": preference.theme, "accent": preference.accent,
            "current_path": requested_path(request),
            "auth_mode": identity.auth_mode,
            "membership": membership,
            "is_administrator": context.is_administrator,
            "administrator_view": administrator_view,
            "can_manage_members": is_matter_owner or context.is_administrator,
            "can_close_matter": is_matter_owner or context.is_administrator,
            "can_delete_conversations": is_matter_owner,
            "session_action_label": (
                "Close Exculpata" if identity.auth_mode == "kerberos" else "Sign out"
            ),
            "activity_url": _query_url(
                "/activity", matter=active.slug if active is not None else ""
            ),
            "activity_initial_count": initial_activity_count,
            "capabilities": bench.capabilities(),
        }

    return (
        activity_center_projection, assistant_context, base_context, matter_readiness_projection,
    )

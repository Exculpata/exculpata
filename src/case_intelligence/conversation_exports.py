"""Portable conversations and their original, scoped answer receipts."""
from __future__ import annotations

import json
from typing import Mapping, Sequence
from .saved_notices import (
    GENERATED_REVIEW_NOTICE, answer_content, answer_introduction, answer_limitation,
    modality_coverage_notice, rejected_answer_content, rejected_answer_notice,
)
from .model_export_notes import append_model_notes
from .branding import PRODUCT_NAME
from .export_contracts import ExportArtifact, ExportBlock, ExportProblem
from .pdf_coverage import PDF_SAVED_RESULT_NOTICE
from .store_records import ConversationRecord, MatterRecord, MessageRecord
from .export_rendering import _now, safe_file_stem, _plain, _artifact


def _citations(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    result: list[str] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        source = _plain(item.get("source_name"))
        location = _plain(item.get("location"))
        if source and location:
            result.append(f"{source} — {location}")
        elif source:
            result.append(source)
    return tuple(result)


def _answer_blocks(message: MessageRecord) -> list[ExportBlock]:
    payload = message.payload
    kind = payload.get("kind")
    blocks: list[ExportBlock] = []
    if payload.get('context_supplied'):
        blocks.append(ExportBlock('Context supplied for this answer — as submitted', 'heading1'))
        blocks.append(ExportBlock(payload['context_supplied']['notice'], 'note'))
        # Complete JSON in the answer export preserves exact serialized requests,
        # versions, attribution and omission reasons without inventing citations.
        blocks.append(ExportBlock(json.dumps(payload['context_supplied'], ensure_ascii=False, indent=2), 'note'))
    source_coverage = payload.get("source_coverage")
    if (
        isinstance(source_coverage, Mapping)
        and source_coverage.get("mode") == "partial"
    ):
        coverage_notice = _plain(source_coverage.get("notice"))
        if coverage_notice:
            blocks.append(ExportBlock(f"Source coverage: {coverage_notice}", "note"))
    review_scope = payload.get("review_scope")
    if isinstance(review_scope, Mapping):
        scope_notice = _plain(review_scope.get("notice"))
        if scope_notice:
            prefix = (
                "Completeness caution"
                if review_scope.get("collection_wide_request") is True
                else "Answer basis"
            )
            blocks.append(ExportBlock(f"{prefix}: {scope_notice}", "note"))
    modality = payload.get("modality_coverage")
    if isinstance(modality, Mapping):
        notice = _plain(modality_coverage_notice(modality.get("notice")))
        if notice:
            blocks.append(ExportBlock(f"Requested source coverage: {notice}", "note"))
    append_model_notes(blocks, payload, ExportBlock)
    if kind == "generated":
        blocks.append(ExportBlock(GENERATED_REVIEW_NOTICE, "note"))
        introduction = answer_introduction(_plain(payload.get("introduction")))
        if introduction:
            blocks.append(ExportBlock(introduction))
        evidence_notice = _plain(payload.get("evidence_notice"))
        if evidence_notice:
            blocks.append(ExportBlock(evidence_notice, "note"))
        claims = payload.get("claims")
        if isinstance(claims, list):
            for claim in claims:
                if not isinstance(claim, Mapping):
                    continue
                text = _plain(claim.get("text"))
                if text:
                    blocks.append(ExportBlock(text, "bullet"))
                for citation in _citations(claim.get("citations")):
                    blocks.append(ExportBlock(f"Source: {citation}", "citation"))
        limitation = payload.get("limitation")
        if isinstance(limitation, Mapping):
            text = _plain(answer_limitation(payload))
            if text:
                blocks.append(ExportBlock(f"Limitation: {text}", "note"))
            for citation in _citations(limitation.get("citations")):
                blocks.append(ExportBlock(f"Source: {citation}", "citation"))
    elif kind == "not-supported":
        text = _plain(rejected_answer_notice(payload.get("missing_information"))) or rejected_answer_notice(message.content)
        blocks.append(ExportBlock(text, "note"))
        for citation in _citations(payload.get("source_matches")):
            blocks.append(ExportBlock(f"Related source passage: {citation}", "citation"))
    else:
        blocks.append(ExportBlock(message.content, "note"))
    case_assistant = payload.get("case_assistant")
    if isinstance(case_assistant, Mapping):
        for gap in case_assistant.get("gaps") or ():
            text = _plain(gap)
            if text:
                blocks.append(ExportBlock(f"Investigation gap: {text}", "note"))
        for account in case_assistant.get("competing_accounts") or ():
            text = _plain(account)
            if text:
                blocks.append(ExportBlock(f"Competing account: {text}", "note"))
        for receipt in case_assistant.get("receipts") or ():
            if not isinstance(receipt, Mapping):
                continue
            rid = _plain(receipt.get("receipt_id"))
            expr = _plain(receipt.get("expression"))
            res = _plain(receipt.get("result"))
            unit = _plain(receipt.get("unit"))
            if expr or res:
                prefix = f"Calculation [{rid}]: " if rid else "Calculation: "
                suffix = f" {unit}" if unit else ""
                rendered = expr if (not res or expr.endswith(f"= {res}")) else f"{expr} = {res}"
                blocks.append(ExportBlock(f"{prefix}{rendered}{suffix}".strip(), "note"))
                for citation in _citations(receipt.get("citations")):
                    blocks.append(ExportBlock(f"Source: {citation}", "citation"))
    search_leads = payload.get("search_leads")
    if isinstance(search_leads, list) and search_leads:
        blocks.append(
            ExportBlock(
                "Saved search leads (direct review — leads, not verified findings):",
                "note",
            )
        )
        for item in search_leads[:25]:
            if not isinstance(item, Mapping):
                continue
            src = _plain(item.get("source_name"))
            loc = _plain(item.get("location"))
            excerpt = _plain(item.get("excerpt"))
            bates = _plain(item.get("bates_label"))
            if not (src or loc or excerpt):
                continue
            head_parts = [part for part in (src, loc, f"Bates {bates}" if bates else "") if part]
            rendered_lead = " — ".join(head_parts)
            if excerpt:
                rendered_lead = f"{rendered_lead}: {excerpt}" if rendered_lead else excerpt
            blocks.append(ExportBlock(f"Search lead: {rendered_lead}", "citation"))
    search_cov = payload.get("search_coverage")
    if isinstance(search_cov, Mapping):
        searched = int(search_cov.get("searched_source_count") or 0)
        total = int(search_cov.get("total_source_count") or 0)
        cov_notice = _plain(search_cov.get("notice"))
        if total > 0 or cov_notice:
            summary_bits = []
            if total > 0:
                summary_bits.append(f"Searched {searched} of {total} sources")
            if search_cov.get("results_capped"):
                summary_bits.append("results capped")
            if search_cov.get("time_budget_hit"):
                summary_bits.append("time budget reached")
            if cov_notice:
                summary_bits.append(cov_notice)
            blocks.append(ExportBlock("Search coverage: " + "; ".join(summary_bits), "note"))
        unsearched = search_cov.get("unsearched_items")
        if isinstance(unsearched, list):
            for u_item in unsearched[:20]:
                if not isinstance(u_item, Mapping):
                    continue
                u_name = _plain(u_item.get("source_name"))
                u_reason = _plain(u_item.get("reason"))
                if u_name or u_reason:
                    detail = f"{u_name} — {u_reason}" if (u_name and u_reason) else (u_name or u_reason)
                    blocks.append(ExportBlock(f"Unsearched or limited content: {detail}", "note"))
        truncated = search_cov.get("truncated_items")
        if isinstance(truncated, list):
            for t_item in truncated[:10]:
                t_text = _plain(t_item)
                if t_text:
                    blocks.append(ExportBlock(f"Search truncation notice: {t_text}", "note"))
    if not blocks:
        blocks.append(ExportBlock(message.content))
    return blocks


def answer_blocks(
    matter: MatterRecord,
    conversation: ConversationRecord,
    answer: MessageRecord,
    question: MessageRecord | None = None,
    *,
    exported_at: str | None = None,
    presentation_notice: str = PDF_SAVED_RESULT_NOTICE,
) -> tuple[ExportBlock, ...]:
    if (
        conversation.matter_id != matter.matter_id
        or answer.role != "assistant"
        or answer.conversation_id != conversation.conversation_id
        or (
            question is not None
            and question.conversation_id != conversation.conversation_id
        )
    ):
        raise ExportProblem("That saved item is not an assistant answer in this conversation.")
    blocks = [
        ExportBlock(matter.display_name, "title"),
        ExportBlock(conversation.title, "subtitle"),
        ExportBlock(f"Exported from {PRODUCT_NAME} at {exported_at or _now()}.", "metadata"),
    ]
    if question is not None:
        blocks.extend(
            (
                ExportBlock("Question", "heading1"),
                ExportBlock(question.content),
            )
        )
    blocks.append(ExportBlock(f"{PRODUCT_NAME} answer", "heading1"))
    if presentation_notice:
        blocks.append(ExportBlock(presentation_notice, "note"))
    blocks.extend(_answer_blocks(answer))
    blocks.append(
        ExportBlock(
            "Review this work product against the cited source material before relying on it.",
            "footer",
        )
    )
    return tuple(blocks)


def conversation_blocks(
    matter: MatterRecord,
    conversation: ConversationRecord,
    messages: Sequence[MessageRecord],
    *,
    exported_at: str | None = None,
    presentation_notice: str = PDF_SAVED_RESULT_NOTICE,
) -> tuple[ExportBlock, ...]:
    if (
        conversation.matter_id != matter.matter_id
        or any(
            message.conversation_id != conversation.conversation_id
            for message in messages
        )
    ):
        raise ExportProblem("Conversation export crossed a matter boundary.")
    blocks = [
        ExportBlock(matter.display_name, "title"),
        ExportBlock(conversation.title, "subtitle"),
        ExportBlock(f"Exported from {PRODUCT_NAME} at {exported_at or _now()}.", "metadata"),
    ]
    question_number = 0
    if presentation_notice:
        blocks.append(ExportBlock(presentation_notice, "note"))
    answer_number = 0
    for message in messages:
        if message.role == "user":
            question_number += 1
            blocks.append(ExportBlock(f"Question {question_number}", "heading1"))
            blocks.append(ExportBlock(message.content))
        else:
            answer_number += 1
            blocks.append(
                ExportBlock(f"{PRODUCT_NAME} answer {answer_number}", "heading1")
            )
            blocks.extend(_answer_blocks(message))
    if not messages:
        blocks.append(ExportBlock("This conversation does not contain any messages yet.", "note"))
    blocks.append(
        ExportBlock(
            "Review generated work product against the cited source material before relying on it.",
            "footer",
        )
    )
    return tuple(blocks)


def export_answer(
    matter: MatterRecord,
    conversation: ConversationRecord,
    answer: MessageRecord,
    question: MessageRecord | None,
    format_name: str,
    *,
    exported_at: str | None = None,
    presentation_notice: str = PDF_SAVED_RESULT_NOTICE,
) -> ExportArtifact:
    created = exported_at or _now()
    blocks = answer_blocks(matter, conversation, answer, question, exported_at=created,
                           presentation_notice=presentation_notice)
    stem = safe_file_stem(f"{matter.display_name}-{conversation.title}-answer")
    return _artifact(blocks, stem=stem, format_name=format_name, created_at=created)


def export_conversation(
    matter: MatterRecord,
    conversation: ConversationRecord,
    messages: Sequence[MessageRecord],
    format_name: str,
    *,
    exported_at: str | None = None,
    presentation_notice: str = PDF_SAVED_RESULT_NOTICE,
) -> ExportArtifact:
    created = exported_at or _now()
    blocks = conversation_blocks(matter, conversation, messages, exported_at=created,
                                 presentation_notice=presentation_notice)
    stem = safe_file_stem(f"{matter.display_name}-{conversation.title}")
    return _artifact(blocks, stem=stem, format_name=format_name, created_at=created)


def _portable_message(message: MessageRecord) -> dict[str, object]:
    result: dict[str, object] = {
        "role": message.role,
        "created_at": message.created_at,
        "content": message.content,
    }
    if message.role == "assistant":
        payload = message.payload
        if payload.get("kind") == "generated":
            result["content"] = answer_content(message.content, _plain(payload.get("introduction")), payload)
        if payload.get("kind") == "not-supported":
            result["content"] = rejected_answer_content(message.content, payload)
        source_coverage = payload.get("source_coverage")
        portable_coverage: dict[str, object] = {}
        if isinstance(source_coverage, Mapping):
            portable_coverage = {
                "mode": "partial"
                if source_coverage.get("mode") == "partial"
                else "complete",
                "searchable_count": int(source_coverage.get("searchable_count") or 0),
                "total_count": int(source_coverage.get("total_count") or 0),
                "excluded_count": int(source_coverage.get("excluded_count") or 0),
                "notice": _plain(source_coverage.get("notice")),
            }
        review_scope = payload.get("review_scope")
        portable_scope: dict[str, object] = {}
        if isinstance(review_scope, Mapping):
            scope_mode = _plain(review_scope.get("mode"))
            if scope_mode not in {
                "focused",
                "focused_orientation",
                "broader_orientation",
            }:
                scope_mode = "focused"
            portable_scope = {
                "mode": scope_mode,
                "collection_wide_request": bool(
                    review_scope.get("collection_wide_request")
                ),
                "searchable_source_count": int(
                    review_scope.get("searchable_source_count") or 0
                ),
                "candidate_passage_count": int(
                    review_scope.get("candidate_passage_count") or 0
                ),
                "candidate_source_count": int(
                    review_scope.get("candidate_source_count") or 0
                ),
                "cited_passage_count": int(
                    review_scope.get("cited_passage_count") or 0
                ),
                "cited_source_count": int(
                    review_scope.get("cited_source_count") or 0
                ),
                "notice": _plain(review_scope.get("notice")),
            }
            if review_scope.get("broad_summary_request"):
                portable_scope["broad_summary_request"] = True
        modality_coverage = payload.get("modality_coverage")
        portable_modality: dict[str, object] = {}
        if isinstance(modality_coverage, Mapping):
            portable_modality = {
                "result": "complete"
                if modality_coverage.get("mode") == "complete"
                else "partial",
                "requested": [
                    _plain(item)
                    for item in modality_coverage.get(
                        "requested_evidence_kinds", []
                    )
                    if _plain(item)
                ]
                if isinstance(
                    modality_coverage.get("requested_evidence_kinds"), list
                )
                else [],
                "used": [
                    _plain(item)
                    for item in modality_coverage.get("used_evidence_kinds", [])
                    if _plain(item)
                ]
                if isinstance(modality_coverage.get("used_evidence_kinds"), list)
                else [],
                "missing": [
                    _plain(item)
                    for item in modality_coverage.get("missing_evidence_kinds", [])
                    if _plain(item)
                ]
                if isinstance(
                    modality_coverage.get("missing_evidence_kinds"), list
                )
                else [],
                "notice": _plain(modality_coverage_notice(modality_coverage.get("notice"))),
            }
        answer_obj: dict[str, object] = {
            "review_notice": GENERATED_REVIEW_NOTICE if payload.get("kind") == "generated" else "",
            "kind": payload.get("kind") if payload.get("kind") in {"generated", "not-supported", "error"} else "saved",
            "introduction": answer_introduction(_plain(payload.get("introduction"))),
            "claims": [
                {
                    "text": _plain(claim.get("text")),
                    "citations": list(_citations(claim.get("citations"))),
                }
                for claim in payload.get("claims", [])
                if isinstance(claim, Mapping)
            ]
            if isinstance(payload.get("claims"), list)
            else [],
            "limitation": _plain(answer_limitation(payload)) if payload.get("kind") == "generated" else _plain(payload.get("limitation", {}).get("text"))
            if isinstance(payload.get("limitation"), Mapping)
            else "",
            "missing_information": _plain(rejected_answer_notice(payload.get("missing_information"))) if payload.get("kind") == "not-supported" else _plain(payload.get("missing_information")),
            "evidence_notice": _plain(payload.get("evidence_notice")),
            "source_matches": list(_citations(payload.get("source_matches"))),
            "source_coverage": portable_coverage,
            "review_scope": portable_scope,
            "requested_source_coverage": portable_modality,
            "context_supplied": payload.get("context_supplied"),
        }
        raw_leads = payload.get("search_leads")
        if isinstance(raw_leads, list) and raw_leads:
            portable_leads: list[dict[str, object]] = []
            for item in raw_leads[:25]:
                if not isinstance(item, Mapping):
                    continue
                entry: dict[str, object] = {
                    "rank": int(item.get("rank") or (len(portable_leads) + 1)),
                    "source_name": _plain(item.get("source_name")),
                    "location": _plain(item.get("location")),
                    "excerpt": _plain(item.get("excerpt")),
                    "evidence_kind": _plain(item.get("evidence_kind")) or "document",
                }
                bates = _plain(item.get("bates_label"))
                if bates:
                    entry["bates_label"] = bates
                att_name = _plain(item.get("attachment_name"))
                if att_name:
                    entry["attachment_name"] = att_name
                if item.get("attachment_part_index"):
                    entry["attachment_part_index"] = int(item["attachment_part_index"])
                signals = item.get("matched_signals")
                if isinstance(signals, list) and signals:
                    entry["matched_signals"] = [_plain(s) for s in signals[:5] if _plain(s)]
                portable_leads.append(entry)
            if portable_leads:
                answer_obj["search_leads"] = portable_leads
        raw_search_cov = payload.get("search_coverage")
        if isinstance(raw_search_cov, Mapping):
            portable_unsearched: list[dict[str, str]] = []
            if isinstance(raw_search_cov.get("unsearched_items"), list):
                for u_item in raw_search_cov["unsearched_items"][:20]:
                    if not isinstance(u_item, Mapping):
                        continue
                    portable_unsearched.append({
                        "source_name": _plain(u_item.get("source_name")),
                        "kind": _plain(u_item.get("kind")),
                        "reason": _plain(u_item.get("reason")),
                    })
            portable_truncated = [
                _plain(t)
                for t in (raw_search_cov.get("truncated_items") or ())[:10]
                if _plain(t)
            ] if isinstance(raw_search_cov.get("truncated_items"), list) else []
            answer_obj["search_coverage"] = {
                "outcome": _plain(raw_search_cov.get("outcome")),
                "notice": _plain(raw_search_cov.get("notice")),
                "searched_source_count": int(raw_search_cov.get("searched_source_count") or 0),
                "total_source_count": int(raw_search_cov.get("total_source_count") or 0),
                "searched_passage_count": int(raw_search_cov.get("searched_passage_count") or 0),
                "extracted_attachment_count": int(raw_search_cov.get("extracted_attachment_count") or 0),
                "indexed_row_count": int(raw_search_cov.get("indexed_row_count") or 0),
                "results_returned": int(raw_search_cov.get("results_returned") or 0),
                "total_candidate_matches": int(raw_search_cov.get("total_candidate_matches") or 0),
                "results_capped": bool(raw_search_cov.get("results_capped")),
                "time_budget_hit": bool(raw_search_cov.get("time_budget_hit")),
                "retrieval_mode": _plain(raw_search_cov.get("retrieval_mode")),
                "semantic_active": bool(raw_search_cov.get("semantic_active")),
                "unsearched_items": portable_unsearched,
                "truncated_items": portable_truncated,
            }
        result["answer"] = answer_obj
    return result

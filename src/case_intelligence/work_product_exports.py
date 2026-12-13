"""Portable, matter-scoped work-product exports generated entirely in memory."""

from __future__ import annotations

from case_intelligence.legacy_names import (
    LEGACY_STEM,
)

import csv
import io
import json
import re
import zipfile
from typing import Mapping, Sequence

from .full_review_exports import export_full_review as export_full_review
from .model_export_notes import append_model_notes
from .branding import PRODUCT_NAME
from .export_contracts import (
    CSV_MEDIA_TYPE as CSV_MEDIA_TYPE, DOCX_MEDIA_TYPE as DOCX_MEDIA_TYPE,
    ExportArtifact as ExportArtifact, ExportBlock as ExportBlock, ExportProblem as ExportProblem,
    JSON_MEDIA_TYPE as JSON_MEDIA_TYPE, MARKDOWN_MEDIA_TYPE as MARKDOWN_MEDIA_TYPE,
    MAX_BUNDLE_UNCOMPRESSED_BYTES as MAX_BUNDLE_UNCOMPRESSED_BYTES, MAX_DOCX_RUNS as MAX_DOCX_RUNS,
    MAX_DOCX_XML_BYTES as MAX_DOCX_XML_BYTES, MAX_EXPORT_TEXT_CHARS as MAX_EXPORT_TEXT_CHARS,
    MAX_READABLE_REVIEW_DECISIONS as MAX_READABLE_REVIEW_DECISIONS,
    MAX_WORKFLOW_EXPORT_BYTES as MAX_WORKFLOW_EXPORT_BYTES, ZIP_MEDIA_TYPE as ZIP_MEDIA_TYPE,
)
from .pdf_coverage import PDF_SAVED_RESULT_NOTICE
from .store_records import (
    ConversationRecord,
    MatterRecord,
    MessageRecord,
    NotebookItemRecord,
    NotebookReferenceRecord,
    ReportCitationRecord,
    ReportRecord,
    ReportSectionRecord,
)
from .export_rendering import (
    _TEXT_PRESENTATION_NOTICE as _TEXT_PRESENTATION_NOTICE,
    _DOCX_LINE_ENDING_NOTICE as _DOCX_LINE_ENDING_NOTICE, _now, safe_file_stem, _plain, _staff_label,
    _staff_actor_label, _source_excerpt, _csv_safe, _markdown_escape as _markdown_escape,
    blocks_to_markdown, blocks_to_docx, _artifact,
)
from .research_exports import (
    validate_research_basis as validate_research_basis, export_research as export_research,
)
from .conversation_exports import (
    _answer_blocks as _answer_blocks, answer_blocks as answer_blocks, conversation_blocks,
    export_answer as export_answer, export_conversation as export_conversation, _portable_message,
)


def _validate_report_export_scope(
    matter: MatterRecord,
    report: ReportRecord,
    sections: Sequence[
        tuple[ReportSectionRecord, Sequence[ReportCitationRecord]]
    ],
) -> None:
    if report.matter_id != matter.matter_id:
        raise ExportProblem("The report crossed a matter boundary.")
    source_names: dict[tuple[str, str], str] = {}
    for section, citations in sections:
        if (
            section.matter_id != matter.matter_id
            or section.report_id != report.report_id
        ):
            raise ExportProblem("The report crossed a matter boundary.")
        for citation in citations:
            if (
                citation.matter_id != matter.matter_id
                or citation.report_id != report.report_id
                or citation.section_id != section.section_id
            ):
                raise ExportProblem("A report citation crossed a matter boundary.")
            if (
                not re.fullmatch(r"[0-9a-f]{32}", citation.document_id or "")
                or not re.fullmatch(r"[0-9a-f]{32}", citation.source_version_id or "")
                or not _plain(citation.source_name)
                or not _plain(citation.location)
            ):
                raise ExportProblem("A report citation has no exact source location.")
            source_key = (citation.document_id, citation.source_version_id)
            prior_name = source_names.setdefault(source_key, citation.source_name)
            if prior_name != citation.source_name:
                raise ExportProblem("A report citation did not match its source.")
            if citation.kind in {"source", "transcript"}:
                if (
                    not re.fullmatch(r"[0-9a-f]{40}", citation.support_token or "")
                    or citation.media_clip_id
                ):
                    raise ExportProblem("A report citation did not match its source.")
            elif citation.kind == "media_clip":
                if (
                    not re.fullmatch(
                        r"media-clip-[0-9a-f]{32}", citation.media_clip_id or ""
                    )
                    or citation.support_token
                    or citation.start_ms < 0
                    or citation.end_ms <= citation.start_ms
                ):
                    raise ExportProblem("A report citation did not match its source.")
            else:
                raise ExportProblem("A report citation has an invalid type.")


def _portable_media_review_status(value: object) -> str:
    return "Staff edits saved" if _plain(value) == "human_reviewed" else "Unconfirmed"


def _portable_overview_coverage(value: object) -> dict[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    try:
        covered = int(value.get("covered_segment_count") or 0)
        total = int(value.get("total_segment_count") or 0)
    except (TypeError, ValueError) as exc:
        raise ExportProblem("Transcript overview coverage is invalid.") from exc
    return {
        "scope": "Full transcript"
        if value.get("mode") == "full"
        else "Representative passages",
        "covered_passages": covered,
        "total_passages": total,
    }


def _validate_notebook_scope(
    matter: MatterRecord,
    entries: Sequence[tuple[NotebookItemRecord, Sequence[NotebookReferenceRecord]]],
) -> None:
    for item, references in entries:
        if item.matter_id != matter.matter_id:
            raise ExportProblem("Notebook export crossed a matter boundary.")
        if any(
            reference.matter_id != matter.matter_id
            or reference.item_id != item.item_id
            for reference in references
        ):
            raise ExportProblem("Notebook export crossed a matter boundary.")


def notebook_blocks(
    matter: MatterRecord,
    entries: Sequence[tuple[NotebookItemRecord, Sequence[NotebookReferenceRecord]]],
    *,
    exported_at: str | None = None,
    heading: str = "Matter notebook",
) -> tuple[ExportBlock, ...]:
    _validate_notebook_scope(matter, entries)
    blocks = [
        ExportBlock(matter.display_name, "title"),
        ExportBlock(heading, "subtitle"),
        ExportBlock(f"Exported from {PRODUCT_NAME} at {exported_at or _now()}.", "metadata"),
    ]
    for index, (item, references) in enumerate(entries, 1):
        blocks.append(ExportBlock(f"{index}. {item.title}", "heading1"))
        blocks.append(
            ExportBlock(
                " · ".join(
                    value
                    for value in (
                        item.item_type.replace("_", " ").title(),
                        item.status.replace("_", " ").title(),
                        "Pinned" if item.is_pinned else "",
                    )
                    if value
                ),
                "metadata",
            )
        )
        if item.date_label:
            blocks.append(ExportBlock(f"Date: {item.date_label}"))
        if item.body:
            blocks.append(ExportBlock(item.body))
        blocks.append(
            ExportBlock(
                f"Created by {_staff_actor_label(item.created_by_name)} at {item.created_at}; "
                f"last updated by {_staff_actor_label(item.updated_by_name)} at {item.updated_at}.",
                "metadata",
            )
        )
        for reference in references:
            blocks.append(
                ExportBlock(
                    f"Source: {reference.source_name} — {reference.location}",
                    "citation",
                )
            )
            blocks.append(ExportBlock(reference.excerpt, "citation"))
    if any(
        item.status == "needs_review" or "candidate for attorney review" in (item.body or "").casefold()
        for item, _ in entries
    ):
        blocks.append(
            ExportBlock(
                "Disclosure-review items are surfaced strictly as candidates for attorney review; "
                "automated flags do not establish legal obligations or conclusions.",
                "note",
            )
        )
    if not entries:
        blocks.append(ExportBlock("No notebook items were present.", "note"))
    blocks.append(
        ExportBlock(
            "Suggested, disputed, and candidate-for-review notebook items require attorney review against their cited source material.",
            "footer",
        )
    )
    return tuple(blocks)


def notebook_csv(
    entries: Sequence[tuple[NotebookItemRecord, Sequence[NotebookReferenceRecord]]]
) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow(
        (
            "Type", "Status", "Title", "Date", "Details", "Pinned", "Origin",
            "Created by", "Created at", "Updated by", "Updated at", "Sources",
        )
    )
    for item, references in entries:
        writer.writerow(
            (
                _csv_safe(_staff_label(item.item_type)),
                _csv_safe(_staff_label(item.status)),
                _csv_safe(item.title),
                _csv_safe(item.date_label),
                _csv_safe(item.body),
                "yes" if item.is_pinned else "no",
                _csv_safe(_staff_label(item.origin)),
                _csv_safe(_staff_actor_label(item.created_by_name)),
                item.created_at,
                _csv_safe(_staff_actor_label(item.updated_by_name)),
                item.updated_at,
                _csv_safe(
                    "; ".join(
                        f"{reference.source_name} — {reference.location}"
                        for reference in references
                    )
                ),
            )
        )
    encoded = ("\ufeff" + output.getvalue()).encode("utf-8")
    if len(encoded) > MAX_EXPORT_TEXT_CHARS:
        raise ExportProblem("This notebook is too large to export as one CSV file.")
    return encoded


def matter_report_blocks(
    matter: MatterRecord,
    conversations: Sequence[tuple[ConversationRecord, Sequence[MessageRecord]]],
    sources: Sequence[Mapping[str, object]],
    notebook_count: int = 0,
    transcript_count: int = 0,
    *,
    exported_at: str,
) -> tuple[ExportBlock, ...]:
    message_count = sum(len(messages) for _, messages in conversations)
    blocks = [
        ExportBlock(matter.display_name, "title"),
        ExportBlock("Matter work-product report", "subtitle"),
        ExportBlock(f"Exported from {PRODUCT_NAME} at {exported_at}.", "metadata"),
    ]
    if matter.descriptor:
        blocks.append(ExportBlock(matter.descriptor))
    blocks.extend(
        (
            ExportBlock("Bundle contents", "heading1"),
            ExportBlock(f"{len(conversations)} saved conversation(s)", "bullet"),
            ExportBlock(f"{message_count} saved message(s)", "bullet"),
            ExportBlock(f"{len(sources)} source inventory record(s)", "bullet"),
            ExportBlock(f"{notebook_count} matter notebook item(s)", "bullet"),
            ExportBlock(f"{transcript_count} reviewed transcript export(s)", "bullet"),
            ExportBlock(
                "Original source files are not included. This bundle contains work product and source references only.",
                "note",
            ),
            ExportBlock("Source inventory", "heading1"),
        )
    )
    if any(source.get("kind") == "PDF" for source in sources):
        from .pdf_coverage import PDF_COVERAGE_NOTICE

        blocks.append(ExportBlock(PDF_COVERAGE_NOTICE, "note"))
    if sources:
        for source in sources:
            label = _plain(source.get("name")) or "Unnamed source"
            kind = _plain(source.get("kind"))
            state = _plain(source.get("state"))
            count_label = _plain(source.get("count_label"))
            details = " · ".join(value for value in (kind, count_label, state) if value)
            blocks.append(ExportBlock(f"{label}{' — ' + details if details else ''}", "bullet"))
    else:
        blocks.append(ExportBlock("No source inventory records were present.", "note"))
    blocks.append(ExportBlock("Conversation index", "heading1"))
    for index, (conversation, messages) in enumerate(conversations, 1):
        blocks.append(
            ExportBlock(
                f"{index}. {conversation.title} — {len(messages)} message(s), last activity {conversation.updated_at}",
                "bullet",
            )
        )
    if not conversations:
        blocks.append(ExportBlock("No saved conversations were present.", "note"))
    return tuple(blocks)


def export_notebook(
    matter: MatterRecord,
    entries: Sequence[tuple[NotebookItemRecord, Sequence[NotebookReferenceRecord]]],
    format_name: str,
    *,
    exported_at: str | None = None,
    heading: str = "Matter notebook",
    stem: str | None = None,
) -> ExportArtifact:
    created = exported_at or _now()
    _validate_notebook_scope(matter, entries)
    filename_stem = safe_file_stem(stem or f"{matter.display_name}-notebook")
    if format_name == "csv":
        return ExportArtifact(notebook_csv(entries), CSV_MEDIA_TYPE, filename_stem + ".csv")
    blocks = notebook_blocks(matter, entries, exported_at=created, heading=heading)
    return _artifact(blocks, stem=filename_stem, format_name=format_name, created_at=created)


def export_report(
    matter: MatterRecord,
    report: ReportRecord,
    sections: Sequence[
        tuple[ReportSectionRecord, Sequence[ReportCitationRecord]]
    ],
    format_name: str,
    *,
    exported_at: str | None = None,
    presentation_notice: str = PDF_SAVED_RESULT_NOTICE,
    model_notice: str = "",
) -> ExportArtifact:
    created = exported_at or _now()
    _validate_report_export_scope(matter, report, sections)
    blocks: list[ExportBlock] = [
        ExportBlock(report.title, "title"),
        ExportBlock(matter.display_name, "subtitle"),
        ExportBlock(
            f"{report.status.title()} work product exported from {PRODUCT_NAME} at {created}.",
            "metadata",
        ),
    ]
    if report.purpose:
        blocks.extend(
            (ExportBlock("Purpose", "heading1"), ExportBlock(report.purpose))
        )
    if presentation_notice:
        blocks.append(ExportBlock(presentation_notice, "note"))
    append_model_notes(blocks, {"model_notice": model_notice}, ExportBlock)
    for index, (section, citations) in enumerate(sections, 1):
        blocks.append(ExportBlock(f"{index}. {section.heading}", "heading1"))
        if section.body:
            blocks.append(ExportBlock(section.body))
        for citation_index, citation in enumerate(citations, 1):
            blocks.append(
                ExportBlock(
                    f"Source {citation_index}: {citation.source_name} — {citation.location}",
                    "citation",
                )
            )
            if citation.excerpt:
                blocks.append(ExportBlock(citation.excerpt, "citation"))
            if citation.kind == "media_clip":
                blocks.append(
                    ExportBlock(
                        "Timestamped recording segment; export or play the saved clip in the matter to verify context.",
                        "note",
                    )
                )
    if not sections:
        blocks.append(ExportBlock("This report does not contain sections yet.", "note"))
    blocks.append(
        ExportBlock(
            "This is review work product. Verify every statement against the cited source material before relying on it.",
            "footer",
        )
    )
    stem = safe_file_stem(f"{matter.display_name}-{report.title}")
    return _artifact(tuple(blocks), stem=stem, format_name=format_name, created_at=created)


def export_matter_bundle(
    matter: MatterRecord,
    conversations: Sequence[tuple[ConversationRecord, Sequence[MessageRecord]]],
    sources: Sequence[Mapping[str, object]],
    notebook: Sequence[
        tuple[NotebookItemRecord, Sequence[NotebookReferenceRecord]]
    ] = (),
    media_work_product: Sequence[Mapping[str, object]] = (),
    additional_work_product: Sequence[Mapping[str, object]] = (),
    *,
    saved_reports: Sequence[Mapping[str, object]] = (),
    exported_at: str | None = None,
) -> ExportArtifact:
    created = exported_at or _now()
    presentation_notice = PDF_SAVED_RESULT_NOTICE
    report = matter_report_blocks(
        matter,
        conversations,
        sources,
        len(notebook),
        len(media_work_product),
        exported_at=created,
    )
    report_markdown = blocks_to_markdown(report)
    report_docx = blocks_to_docx(report, title=matter.display_name, created_at=created)
    conversation_files: list[dict[str, object]] = []
    portable_conversations: list[dict[str, object]] = []
    output = io.BytesIO()
    uncompressed_bytes = 0
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        def write_member(path: str, body: bytes) -> None:
            nonlocal uncompressed_bytes
            projected = uncompressed_bytes + len(body)
            if projected > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                raise ExportProblem(
                    "This bundle is too large to prepare at once. Export the conversations individually."
                )
            archive.writestr(path, body)
            uncompressed_bytes = projected

        write_member("matter-report.md", report_markdown)
        write_member("matter-report.docx", report_docx)
        write_member(
            "README.txt",
            (
                f"{PRODUCT_NAME} work-product bundle\n\n"
                "This package contains saved conversations, generated work product, "
                "and source inventory references. It does not contain original source files.\n"
                "Matter notebook exports include staff-authored and review-state work product.\n"
                "Saved draft and final Reports are included as editable Markdown and Word "
                "documents under reports/ and listed in manifest.json.\n"
                "Transcript exports, available transcript overviews, and a clip inventory are "
                "included when media was reviewed; recording and clip bytes are not included.\n"
                "Transcript overviews are fallible orientation and are not findings about what occurred.\n"
                "Completed investigation and every-source ledgers are included under "
                "investigations/ and source-checks/.\n"
                "Verify generated statements against the cited records before relying on them.\n"
            ).encode("utf-8"),
        )
        used_names: set[str] = set()
        for index, (conversation, messages) in enumerate(conversations, 1):
            base = f"{index:03d}-{safe_file_stem(conversation.title, 'conversation')}"
            candidate = base
            suffix = 2
            while candidate.casefold() in used_names:
                candidate = f"{base}-{suffix}"
                suffix += 1
            used_names.add(candidate.casefold())
            blocks = conversation_blocks(
                matter, conversation, messages, exported_at=created,
                presentation_notice=presentation_notice,
            )
            markdown_path = f"conversations/{candidate}.md"
            docx_path = f"conversations/{candidate}.docx"
            write_member(markdown_path, blocks_to_markdown(blocks))
            write_member(
                docx_path,
                blocks_to_docx(blocks, title=conversation.title, created_at=created),
            )
            conversation_files.append(
                {
                    "title": conversation.title,
                    "message_count": len(messages),
                    "updated_at": conversation.updated_at,
                    "markdown": markdown_path,
                    "docx": docx_path,
                }
            )
            portable_conversations.append(
                {
                    "title": conversation.title,
                    "created_at": conversation.created_at,
                    "updated_at": conversation.updated_at,
                    "messages": [_portable_message(message) for message in messages],
                    **({"presentation_notice": presentation_notice} if presentation_notice else {}),
                }
            )
        notebook_report = notebook_blocks(
            matter, notebook, exported_at=created
        )
        write_member("notebook/matter-notebook.md", blocks_to_markdown(notebook_report))
        write_member(
            "notebook/matter-notebook.docx",
            blocks_to_docx(notebook_report, title="Matter notebook", created_at=created),
        )
        write_member("notebook/matter-notebook.csv", notebook_csv(notebook))
        portable_notebook = [
            {
                "type": _staff_label(item.item_type),
                "status": _staff_label(item.status),
                "title": item.title,
                "details": item.body,
                "date": item.date_label,
                "pinned": bool(item.is_pinned),
                "origin": _staff_label(item.origin),
                "created_by": _staff_actor_label(item.created_by_name),
                "created_at": item.created_at,
                "updated_by": _staff_actor_label(item.updated_by_name),
                "updated_at": item.updated_at,
                "sources": [
                    {
                        "name": reference.source_name,
                        "location": reference.location,
                        "excerpt": _source_excerpt(reference.excerpt),
                    }
                    for reference in references
                ],
            }
            for item, references in notebook
        ]
        write_member(
            "notebook/notebook.json",
            json.dumps(
                {"schema": f"{LEGACY_STEM}-notebook-v1", "items": portable_notebook},
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8"),
        )
        media_manifest: list[dict[str, object]] = []
        clip_inventory: list[dict[str, object]] = []
        summary_count = 0
        used_media_names: set[str] = set()
        for index, item in enumerate(media_work_product, 1):
            if item.get("matter_id") != matter.matter_id:
                raise ExportProblem("Transcript export crossed a matter boundary.")
            source_name = _plain(item.get("source_name")) or f"Recording {index}"
            source_kind = _plain(item.get("source_kind")) or "Transcript"
            base = f"{index:03d}-{safe_file_stem(source_name, 'recording')}"
            candidate = base
            suffix = 2
            while candidate.casefold() in used_media_names:
                candidate = f"{base}-{suffix}"
                suffix += 1
            used_media_names.add(candidate.casefold())
            paths: dict[str, str] = {}
            for format_name, extension in (("markdown", ".md"), ("srt", ".srt"), ("json", ".json")):
                body = item.get(format_name)
                if not isinstance(body, bytes):
                    raise ExportProblem("A transcript export could not be prepared safely.")
                path = f"transcripts/{candidate}{extension}"
                write_member(path, body)
                paths[format_name] = path
            summary_path = ""
            summary_body = item.get("summary_markdown")
            if summary_body is not None:
                if not isinstance(summary_body, bytes):
                    raise ExportProblem("A transcript overview could not be prepared safely.")
                summary_path = f"transcript-overviews/{candidate}.md"
                write_member(summary_path, summary_body)
                summary_count += 1
            summary_coverage = item.get("summary_coverage")
            if summary_coverage is not None and not isinstance(summary_coverage, Mapping):
                raise ExportProblem("Transcript overview coverage is invalid.")
            clips = item.get("clips")
            if not isinstance(clips, Sequence) or isinstance(clips, (str, bytes)):
                raise ExportProblem("A media clip inventory could not be prepared safely.")
            for clip in clips:
                if not isinstance(clip, Mapping):
                    raise ExportProblem("A media clip inventory could not be prepared safely.")
                clip_inventory.append(
                    {
                        "source": source_name,
                        "title": _plain(clip.get("title")),
                        "start": _plain(clip.get("start")),
                        "end": _plain(clip.get("end")),
                        "created_at": _plain(clip.get("created_at")),
                    }
                )
            media_manifest.append(
                {
                    "source_name": source_name,
                    "source_kind": source_kind,
                    "review_status": _portable_media_review_status(
                        item.get("review_state")
                    ),
                    "segment_count": int(item.get("segment_count") or 0),
                    "exports": paths,
                    "overview": summary_path or None,
                    "overview_coverage": _portable_overview_coverage(
                        summary_coverage
                    ),
                    "clip_count": len(clips),
                }
            )
        clip_output = io.StringIO(newline="")
        clip_writer = csv.DictWriter(
            clip_output,
            fieldnames=("source", "title", "start", "end", "created_at"),
            lineterminator="\r\n",
        )
        clip_writer.writeheader()
        for clip in clip_inventory:
            clip_writer.writerow({key: _csv_safe(value) for key, value in clip.items()})
        write_member(
            "media/clip-inventory.csv",
            ("\ufeff" + clip_output.getvalue()).encode("utf-8"),
        )
        write_member(
            "media/media-work-product.json",
            json.dumps(
                {
                    "schema": f"{LEGACY_STEM}-media-work-product-v2",
                    "original_media_included": False,
                    "overview_count": summary_count,
                    "transcripts": media_manifest,
                    "clips": clip_inventory,
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8"),
        )
        report_files: list[dict[str, object]] = []
        for index, item in enumerate(saved_reports, 1):
            if item.get("matter_id") != matter.matter_id:
                raise ExportProblem("Report export crossed a matter boundary.")
            title = _plain(item.get("title"))
            status = item.get("status")
            section_count = item.get("section_count")
            if (
                not title
                or status not in {"draft", "final"}
                or not isinstance(section_count, int)
                or section_count < 0
            ):
                raise ExportProblem("A saved Report could not be packaged safely.")
            base = f"reports/{index:03d}-{safe_file_stem(title, 'report')}"
            entry: dict[str, object] = {
                "title": title,
                "status": status,
                "section_count": section_count,
                "updated_at": _plain(item.get("updated_at")),
            }
            for format_name, extension in (("markdown", "md"), ("docx", "docx")):
                body = item.get(format_name)
                if not isinstance(body, bytes):
                    raise ExportProblem("A saved Report could not be packaged safely.")
                path = f"{base}.{extension}"
                write_member(path, body)
                entry[format_name] = path
            report_files.append(entry)
        additional_manifest: list[dict[str, object]] = []
        seen_additional_paths: set[str] = set()
        for item in additional_work_product:
            path = str(item.get("path") or "")
            body = item.get("body")
            kind = _plain(item.get("kind"))
            if (
                not re.fullmatch(
                    r"(?:investigations|source-checks|intake|entities|assertions|context)/"
                    r"[A-Za-z0-9][A-Za-z0-9._/-]{0,240}",
                    path,
                )
                or kind not in {"investigation", "source_check", "intake_receipt", "full_text_review", "entity", "entity_discovery", "assertion", "context_selection", "answer_context", "matter_purpose", "source_roles"}
                or ".." in path.split("/")
                or path.casefold() in seen_additional_paths
                or not isinstance(body, bytes)
            ):
                raise ExportProblem("Additional work product could not be packaged safely.")
            seen_additional_paths.add(path.casefold())
            write_member(path, body)
            additional_manifest.append(
                {"kind": kind, "path": path, "bytes": len(body)}
            )
        manifest = {
            "schema": f"{LEGACY_STEM}-work-product-bundle-v1",
            "exported_at": created,
            "matter": {
                "name": matter.display_name,
                "description": matter.descriptor,
            },
            "original_source_files_included": False,
            "source_count": len(sources),
            "conversation_count": len(conversations),
            "notebook_count": len(notebook),
            "transcript_count": len(media_work_product),
            "transcript_overview_count": summary_count,
            "clip_count": len(clip_inventory),
            "report_count": len(report_files),
            "reports": report_files,
            "additional_work_product_count": len(additional_manifest),
            "additional_work_product": additional_manifest,
            "conversations": conversation_files,
        }
        write_member(
            "manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        write_member(
            "conversations.json",
            json.dumps(
                {"schema": f"{LEGACY_STEM}-conversations-v1", "conversations": portable_conversations},
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8"),
        )
    if output.tell() > MAX_BUNDLE_UNCOMPRESSED_BYTES:
        raise ExportProblem(
            "This bundle is too large to prepare at once. Export the conversations individually."
        )
    return ExportArtifact(
        output.getvalue(),
        ZIP_MEDIA_TYPE,
        safe_file_stem(f"{matter.display_name}-work-product") + ".zip",
    )
